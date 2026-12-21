#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Optional browser render fallback for JavaScript-only media pages.

This module is only used when the caller explicitly asks for rendering (``sa.py
inspect URL --render`` / ``sa.py download URL --render``). Normal static
extraction never imports it and it requires nothing beyond the standard library
to import.

Two optional backends are supported:

- ``playwright``: lazily imports ``playwright.sync_api`` and launches headless
  Chromium. If Playwright (or its Chromium binary) is missing, a clear
  :class:`BrowserUnavailableError` with install guidance is raised.
- ``obscura``: runs a locally installed normal (non-stealth) ``obscura`` CLI
  binary discovered on ``PATH`` or via ``OBSCURA_BIN``.

Nothing is installed or downloaded automatically. Stealth/anti-detection
modes, logins, cookies, DRM and bot-challenge bypasses are intentionally not
supported. Each render uses a fresh context and is bounded by a timeout.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import embed  # noqa: E402  (local module next to this script)

INSTALL_HINT = "pip install playwright && playwright install chromium"
OBSCURA_URL = "https://github.com/h4ckf0r0day/obscura"
OBSCURA_BIN_ENV = "OBSCURA_BIN"
OBSCURA_PATH_ENV = "SOURCE_ANYTHING_OBSCURA_PATH"
BROWSER_PATH_ENV = "SOURCE_ANYTHING_BROWSER_PATH"
RENDER_BACKEND_ENV = "SOURCE_ANYTHING_RENDER_BACKEND"
BACKENDS = ("auto", "playwright", "obscura")

DEFAULT_TIMEOUT = 25
DEFAULT_SETTLE_MS = 1200
DEFAULT_MEDIA_WAIT_MS = 3500
MIN_MEDIA_BYTES = 8 * 1024
MAX_NETWORK_CANDIDATES = 20
MAX_RECORDED_RESPONSES = 200

_PLAYWRIGHT_MIMES_DIRECT = dict(embed.MIME_DIRECT)
_PLAYWRIGHT_MIMES_STREAM = dict(embed.MIME_STREAM)
_SKIP_NETWORK_EXTS = {
    ".ts",
    ".m4s",
    ".m4f",
    ".cmfv",
    ".cmfa",
    ".aac",
    ".mp3",
    ".ogg",
    ".oga",
    ".wav",
    ".vtt",
    ".srt",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".avif",
    ".svg",
    ".ico",
    ".css",
    ".js",
    ".json",
    ".html",
    ".htm",
    ".xml",
}
_DOM_META_PRIORITIES = {
    "og:video:secure_url": 10,
    "og:video:url": 11,
    "og:video": 12,
    "twitter:player:stream": 13,
    "video:content_loc": 14,
    "contenturl": 15,
}

# Runs inside the rendered page. It only reads public DOM state (no forms,
# credentials, storage or cookies) and returns data suitable for JSON.
DOM_COLLECT_JS = r"""() => {
  const clean = (value) => (typeof value === "string" ? value.trim() : "");
  const videos = Array.from(document.querySelectorAll("video")).map((v) => ({
    currentSrc: clean(v.currentSrc),
    src: clean(v.getAttribute("src")),
    poster: clean(v.getAttribute("poster")),
    title: clean(v.getAttribute("title") || v.getAttribute("aria-label")),
    duration: Number.isFinite(v.duration) ? v.duration : null
  }));
  const sources = Array.from(document.querySelectorAll("source")).map((s) => ({
    src: clean(s.getAttribute("src")),
    srcset: clean(s.getAttribute("srcset")),
    type: clean(s.getAttribute("type")),
    parent: s.parentElement ? s.parentElement.tagName.toLowerCase() : ""
  }));
  const iframes = Array.from(document.querySelectorAll("iframe")).map((f) => ({
    src: clean(f.getAttribute("src") || f.src),
    title: clean(f.getAttribute("title"))
  }));
  const metas = Array.from(document.querySelectorAll("meta[property], meta[name], meta[itemprop]")).map((m) => ({
    key: clean(m.getAttribute("property") || m.getAttribute("name") || m.getAttribute("itemprop")),
    content: clean(m.getAttribute("content"))
  }));
  const jsonld = Array.from(document.querySelectorAll('script[type="application/ld+json"]')).map((s) => s.textContent || "");
  const licenses = Array.from(document.querySelectorAll('a[rel~="license"], link[rel~="license"]')).map((a) => clean(a.getAttribute("href") || a.href));
  const scripts = Array.from(document.querySelectorAll("script:not([src])")).map((s) => s.textContent || "").join("\n").slice(0, 300000);
  return {
    title: clean(document.title),
    url: location.href,
    videos,
    sources,
    iframes,
    metas,
    jsonld,
    licenses,
    scripts
  };
}"""

_OBSCURA_EVAL_JS = (
    "(() => { const collect = " + DOM_COLLECT_JS + "; const data = collect(); "
    "data.resources = (typeof performance !== 'undefined' && performance.getEntriesByType) "
    "? performance.getEntriesByType('resource').map((e) => e.name) : []; "
    "return JSON.stringify(data); })()"
)


class BrowserUnavailableError(RuntimeError):
    """Optional render backend (Playwright or Obscura) is not installed."""


class BrowserRenderError(RuntimeError):
    """The optional render backend was available but could not render the page."""


def _short(exc: Any, limit: int = 240) -> str:
    text = str(exc or "").strip()
    first = text.splitlines()[0] if text else type(exc).__name__
    return first[:limit]


def _is_http_url(url: Any) -> bool:
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _playwright_missing_message() -> str:
    return (
        "Playwright is not installed. --render is optional; install it with: "
        f"{INSTALL_HINT} (or use a normal Obscura binary with --render-backend obscura / "
        f"{OBSCURA_BIN_ENV}). Playwright and browsers are never installed automatically."
    )


def _obscura_missing_message(obscura_bin: Optional[str] = None) -> str:
    override = (obscura_bin or os.environ.get(OBSCURA_BIN_ENV) or os.environ.get(OBSCURA_PATH_ENV) or "").strip()
    if override:
        where = f"the configured Obscura path {override!r} is not an executable file"
    else:
        where = f"no `obscura` binary was found on PATH or via {OBSCURA_BIN_ENV}"
    return (
        f"Obscura backend requested, but {where}. Download a normal (non-stealth) release from "
        f"{OBSCURA_URL} and put `obscura` on PATH or set {OBSCURA_BIN_ENV}=/path/to/obscura. "
        "Nothing is installed or downloaded automatically, and Source Anything never uses Obscura's stealth mode."
    )


def _no_backend_message() -> str:
    return (
        "--render needs an optional browser backend, but neither Playwright nor Obscura is available. "
        f"Playwright: {INSTALL_HINT}. Obscura: download a normal (non-stealth) release from {OBSCURA_URL} "
        f"and put `obscura` on PATH or set {OBSCURA_BIN_ENV}=/path/to/obscura. "
        "Source Anything never installs or downloads these automatically; normal sa.py commands work without --render."
    )


def _load_playwright() -> Any:
    """Lazily import Playwright's sync API; never installs anything."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError as exc:
        raise BrowserUnavailableError(_playwright_missing_message()) from exc
    return sync_playwright


def _playwright_installed() -> bool:
    try:
        return importlib.util.find_spec("playwright") is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _find_obscura(obscura_bin: Optional[str] = None) -> Optional[str]:
    override = (
        obscura_bin
        or os.environ.get(OBSCURA_BIN_ENV)
        or os.environ.get(OBSCURA_PATH_ENV)
        or ""
    ).strip()
    if override:
        path = os.path.expanduser(override)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
        resolved = shutil.which(override)
        return resolved
    return shutil.which("obscura")


def _require_obscura(obscura_bin: Optional[str] = None) -> str:
    binary = _find_obscura(obscura_bin)
    if not binary:
        raise BrowserUnavailableError(_obscura_missing_message(obscura_bin))
    return binary


def available_backends() -> list[str]:
    """Return installed optional render backends (does not import Playwright)."""
    found: list[str] = []
    if _playwright_installed():
        found.append("playwright")
    if _find_obscura() is not None:
        found.append("obscura")
    return found


def _resolve_backend(
    backend: Optional[str],
    *,
    playwright_api: Any = None,
    obscura_bin: Optional[str] = None,
) -> str:
    choice = (backend or os.environ.get(RENDER_BACKEND_ENV) or "auto").strip().lower()
    if choice not in BACKENDS:
        raise ValueError(f"unknown render backend {choice!r} (choose from: auto, playwright, obscura)")
    if choice == "playwright":
        if playwright_api is None and not _playwright_installed():
            raise BrowserUnavailableError(_playwright_missing_message())
        return "playwright"
    if choice == "obscura":
        _require_obscura(obscura_bin)
        return "obscura"
    # auto: use whichever optional backend is actually present.
    if playwright_api is not None or _playwright_installed():
        return "playwright"
    if _find_obscura(obscura_bin) is not None:
        return "obscura"
    raise BrowserUnavailableError(_no_backend_message())


# --------------------------------------------------------------------------
# Network response records and candidate classification
# --------------------------------------------------------------------------

def _response_record(response: Any) -> Optional[dict]:
    """Capture only cheap metadata from a Playwright response (never its body)."""
    try:
        headers = getattr(response, "headers", None) or {}
        lower = {str(key).lower(): str(value) for key, value in dict(headers).items()}
        request = getattr(response, "request", None)
        resource_type = getattr(request, "resource_type", "") if request is not None else ""
        return {
            "url": str(getattr(response, "url", "") or ""),
            "status": int(getattr(response, "status", 0) or 0),
            "content_type": lower.get("content-type", ""),
            "content_length": lower.get("content-length", ""),
            "content_range": lower.get("content-range", ""),
            "resource_type": str(resource_type or ""),
        }
    except Exception:  # noqa: BLE001 - response metadata is best effort
        return None


def _parse_non_negative_int(value: Any) -> Optional[int]:
    text = str(value or "").strip()
    if not text or not text.isdigit():
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _record_total_size(record: dict) -> Optional[int]:
    total: Optional[int] = None
    content_range = str(record.get("content_range") or "")
    if content_range:
        match = re.search(r"/\s*(\d+)\s*$", content_range)
        if match:
            total = int(match.group(1))
    length = _parse_non_negative_int(record.get("content_length"))
    if length is not None:
        total = max(total or 0, length)
    return total


def _path_ext(url: str) -> str:
    try:
        path = urllib.parse.urlsplit(url).path.lower()
    except ValueError:
        return ""
    filename = path.rsplit("/", 1)[-1]
    return "." + filename.rsplit(".", 1)[-1] if "." in filename else ""


def _network_seed(record: dict) -> Optional[dict]:
    if not isinstance(record, dict):
        return None
    url = str(record.get("url") or "").strip()
    if not url or not _is_http_url(url):
        return None
    status = _parse_non_negative_int(record.get("status"))
    if status is not None and not (200 <= status < 300 or status == 206):
        return None
    content_type = str(record.get("content_type") or "").split(";")[0].strip().lower()
    if embed.is_tracker_url(url):
        return None
    ext = _path_ext(url)
    if ext in _SKIP_NETWORK_EXTS:
        return None

    url_kind: Optional[str] = None
    if ext in embed.STREAM_EXTS:
        url_kind = "stream"
    elif ext in embed.DIRECT_EXTS:
        url_kind = "direct"

    if content_type.startswith(("audio/", "image/")):
        return None
    if content_type.startswith("text/html") or content_type in (
        "application/json",
        "application/javascript",
        "application/x-javascript",
    ):
        return None
    if content_type.startswith("text/") and url_kind != "stream":
        return None
    if (content_type in ("application/xml", "text/xml")) and url_kind != "stream":
        return None

    mime_kind: Optional[str] = None
    if content_type in _PLAYWRIGHT_MIMES_STREAM:
        mime_kind = "stream"
    elif content_type in _PLAYWRIGHT_MIMES_DIRECT:
        mime_kind = "direct"
    kind = url_kind or mime_kind
    if not kind:
        return None

    if kind == "direct":
        size = _record_total_size(record)
        if size is not None and size < MIN_MEDIA_BYTES:
            return None

    hint = _PLAYWRIGHT_MIMES_DIRECT.get(content_type) or _PLAYWRIGHT_MIMES_STREAM.get(content_type)
    if not hint and ext:
        hint = ext if ext in (embed.DIRECT_EXTS + embed.STREAM_EXTS) else None
    label = content_type or (ext.lstrip(".") if ext else "media")
    return {
        "url": url,
        "source": f"network:{label}",
        "priority": 22 if kind == "direct" else 25,
        "mime": content_type if mime_kind else None,
        "allow_extensionless": bool(mime_kind),
        "kind_hint": None,
        "trailer": embed.is_trailer_url(url),
    }


def _network_seeds(records: Optional[list[dict]]) -> list[dict]:
    seeds: list[dict] = []
    for record in records or []:
        seed = _network_seed(record)
        if seed:
            seeds.append(seed)
    return seeds


def build_network_candidates(records: Optional[list[dict]], base_url: str, limit: int = MAX_NETWORK_CANDIDATES) -> list[dict]:
    """Classify captured network response metadata into standard candidates."""
    return embed.finalize_candidates(_network_seeds(records), base_url, limit=limit)


def _resource_seeds(urls: Optional[list[Any]], base_url: str) -> list[dict]:
    """Turn resource-timing URLs (Obscura eval mode) into seed dicts."""
    seeds: list[dict] = []
    for raw in urls or []:
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if not text or text.lower().startswith(("blob:", "data:", "javascript:")):
            continue
        if _path_ext(text) not in (embed.DIRECT_EXTS + embed.STREAM_EXTS):
            continue
        seeds.append(
            {
                "url": text,
                "source": "dom:resource",
                "priority": 24,
                "mime": None,
                "allow_extensionless": False,
                "kind_hint": None,
                "trailer": embed.is_trailer_url(text),
            }
        )
    return seeds


# --------------------------------------------------------------------------
# DOM data helpers (shared by both backends)
# --------------------------------------------------------------------------

def dom_extras(dom: Any) -> tuple[list[dict], list[str], list[str]]:
    """Return (seeds, blob_reasons, license_links) from DOM_COLLECT_JS output."""
    seeds: list[dict] = []
    blob_reasons: list[str] = []
    licenses: list[str] = []
    if not isinstance(dom, dict):
        return seeds, blob_reasons, licenses

    def add_blob_reason(reason: str) -> None:
        if reason not in blob_reasons:
            blob_reasons.append(reason)

    for video in dom.get("videos") or []:
        if not isinstance(video, dict):
            continue
        trailer = embed.is_trailer_text(video.get("title") or "")
        for key, label, priority in (
            ("currentSrc", "dom:video.currentSrc", 16),
            ("src", "dom:video.src", 30),
        ):
            raw = str(video.get(key) or "").strip()
            if not raw:
                continue
            if raw.lower().startswith("blob:"):
                add_blob_reason("blob: video.currentSrc (MSE)")
                continue
            if raw.lower().startswith(("data:", "javascript:")):
                continue
            seeds.append(
                {
                    "url": raw,
                    "source": label,
                    "priority": priority,
                    "trailer": trailer,
                    "kind_hint": "direct",
                    "allow_extensionless": True,
                }
            )

    for source in dom.get("sources") or []:
        if not isinstance(source, dict):
            continue
        parent = str(source.get("parent") or "").lower()
        source_type = str(source.get("type") or "").strip().lower()
        if parent == "audio" or source_type.startswith("audio/"):
            continue
        values: list[str] = []
        if str(source.get("src") or "").strip():
            values.append(str(source["src"]).strip())
        for raw, _descriptor in embed.parse_srcset_urls(source.get("srcset") or ""):
            values.append(raw)
        for raw in values:
            if raw.lower().startswith("blob:"):
                add_blob_reason("blob: <source> (MSE)")
                continue
            if raw.lower().startswith(("data:", "javascript:")):
                continue
            if _path_ext(raw) in (embed.DIRECT_EXTS + embed.STREAM_EXTS) or source_type.startswith("video/"):
                seeds.append(
                    {
                        "url": raw,
                        "source": "dom:<source>",
                        "priority": 31,
                        "mime": source_type or None,
                        "trailer": False,
                        "allow_extensionless": source_type.startswith("video/"),
                    }
                )

    for iframe in dom.get("iframes") or []:
        if isinstance(iframe, dict):
            raw = str(iframe.get("src") or "").strip()
            title_hint = iframe.get("title") or ""
        else:
            raw = str(iframe or "").strip()
            title_hint = ""
        if not raw or raw.lower().startswith(("about:", "javascript:", "data:", "blob:")):
            continue
        seeds.append(
            {
                "url": raw,
                "source": "dom:<iframe>",
                "priority": 46,
                "kind_hint": "iframe",
                "trailer": embed.is_trailer_text(title_hint),
            }
        )

    for meta in dom.get("metas") or []:
        if not isinstance(meta, dict):
            continue
        key = str(meta.get("key") or "").strip().lower()
        content = str(meta.get("content") or "").strip()
        if content and key in _DOM_META_PRIORITIES:
            seeds.append(
                {
                    "url": content,
                    "source": f"dom:meta:{key}",
                    "priority": _DOM_META_PRIORITIES[key],
                }
            )

    for block in dom.get("jsonld") or []:
        if not isinstance(block, str) or not block.strip():
            continue
        try:
            data = json.loads(block)
        except (ValueError, TypeError):
            continue
        seeds.extend(embed.seeds_from_jsonld(data))

    for href in dom.get("licenses") or []:
        if isinstance(href, str) and href.strip():
            licenses.append(href.strip())
    return seeds, blob_reasons, licenses


def _first_license(links: list[str], final_url: str) -> Optional[str]:
    for href in links:
        try:
            resolved = urllib.parse.urljoin(final_url, href)
            parts = urllib.parse.urlsplit(resolved)
        except ValueError:
            continue
        if parts.scheme in ("http", "https") and parts.netloc:
            return resolved
    return None


def _clean_title(value: Any) -> Optional[str]:
    title = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(title) > 180:
        title = title[:179].rstrip() + "…"
    return title or None


def _assemble_result(
    final_url: str,
    *,
    html_text: str = "",
    dom: Any = None,
    response_records: Optional[list[dict]] = None,
    resource_urls: Optional[list[Any]] = None,
    max_candidates: int = 40,
    backend: str = "",
) -> dict:
    dom = dom if isinstance(dom, dict) else {}
    if html_text:
        extracted = embed.extract_embedded(html_text, final_url)
    else:
        extracted = {
            "title": None,
            "license_url": None,
            "needs_render": False,
            "render_reasons": [],
            "candidates": [],
        }

    seeds: list[dict] = []
    reasons: list[str] = []

    def add_reason(reason: Any) -> None:
        text = str(reason or "").strip()
        if text and text not in reasons:
            reasons.append(text)

    for candidate in extracted.get("candidates") or []:
        if candidate.get("kind") == "render":
            continue
        seeds.append(
            {
                "url": candidate.get("url"),
                "source": candidate.get("source") or "dom",
                "priority": candidate.get("priority", 50),
                "kind": candidate.get("kind"),
                "extension": candidate.get("extension"),
                "finalized": True,
                "trailer": False,
            }
        )
    for reason in extracted.get("render_reasons") or []:
        add_reason(reason)

    dom_seeds_list, dom_blob_reasons, license_links = dom_extras(dom)
    seeds.extend(dom_seeds_list)
    for reason in dom_blob_reasons:
        add_reason(reason)

    if not html_text:
        scripts = dom.get("scripts")
        if isinstance(scripts, str):
            script_list = [scripts] if scripts.strip() else []
        elif isinstance(scripts, list):
            script_list = [str(item) for item in scripts if item]
        else:
            script_list = []
        script_seeds, script_reasons = embed.analyze_inline_scripts(script_list)
        seeds.extend(script_seeds)
        for reason in script_reasons:
            add_reason(reason)

    seeds.extend(_network_seeds(response_records))
    seeds.extend(_resource_seeds(resource_urls, final_url))

    candidates = embed.finalize_candidates(seeds, final_url, limit=max_candidates)
    has_playable = any(item.get("kind") in ("direct", "stream") for item in candidates)
    needs_render = bool(reasons) and not has_playable
    if needs_render:
        reason_text = "; ".join(reasons[:2])[:160]
        candidates.insert(
            0,
            {
                "url": final_url,
                "kind": "render",
                "source": f"render-needed: {reason_text}",
                "priority": 5,
                "extension": None,
            },
        )

    title = _clean_title(extracted.get("title") or dom.get("title"))
    license_url = extracted.get("license_url") or _first_license(license_links, final_url)
    return {
        "title": title,
        "final_url": final_url,
        "license_url": license_url,
        "needs_render": needs_render,
        "render_reasons": reasons,
        "candidates": candidates,
        "rendered": True,
        "render_backend": backend or None,
    }


# --------------------------------------------------------------------------
# Playwright backend
# --------------------------------------------------------------------------

def _launch_error(exc: Any, browser_path: Optional[str]) -> BrowserRenderError:
    detail = _short(exc)
    lowered = str(exc).lower()
    if any(
        token in lowered
        for token in ("executable", "browser", "chromium", "playwright install", "doesn't exist", "not found", "missing")
    ):
        hint = (
            f"Run: playwright install chromium (or set {BROWSER_PATH_ENV}=/path/to/chrome). "
            "Source Anything never downloads browsers automatically."
        )
        return BrowserRenderError(f"could not launch headless Chromium: {detail}. {hint}")
    return BrowserRenderError(f"could not launch headless Chromium: {detail}")


def _render_with_playwright(
    url: str,
    *,
    timeout: int,
    settle_ms: int,
    media_wait_ms: int,
    max_candidates: int,
    playwright_api: Any = None,
    browser_path: Optional[str] = None,
) -> dict:
    api = playwright_api if playwright_api is not None else _load_playwright()
    path = browser_path or os.environ.get(BROWSER_PATH_ENV, "").strip() or None
    if path:
        path = os.path.expanduser(path)
        if not os.path.exists(path):
            raise BrowserRenderError(
                f"{BROWSER_PATH_ENV} points to {path!r}, which does not exist. "
                "Set it to a Chromium/Chrome binary or unset it."
            )
    records: list[dict] = []
    pw_context: Any = None
    entered_pw = False
    browser: Any = None
    context: Any = None
    page: Any = None
    try:
        try:
            candidate = api()
            pw_context = candidate
            if hasattr(candidate, "__enter__"):
                playwright = candidate.__enter__()
                entered_pw = True
            else:
                playwright = candidate
        except BrowserUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BrowserRenderError(f"could not start Playwright: {type(exc).__name__}: {_short(exc)}") from exc

        try:
            launch_kwargs: dict[str, Any] = {"headless": True}
            if path:
                launch_kwargs["executable_path"] = path
            browser = playwright.chromium.launch(**launch_kwargs)
            context = browser.new_context()
            page = context.new_page()
        except BrowserUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _launch_error(exc, path) from exc

        def on_response(response: Any) -> None:
            if len(records) >= MAX_RECORDED_RESPONSES:
                return
            record = _response_record(response)
            if record:
                records.append(record)

        try:
            page.on("response", on_response)
        except Exception:  # noqa: BLE001
            pass

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__.lower()
            message = str(exc)
            if "timeout" in name or "timeout" in message.lower():
                raise BrowserRenderError(f"timed out loading {url} after {timeout}s") from exc
            raise BrowserRenderError(f"could not load {url}: {type(exc).__name__}: {_short(exc)}") from exc

        # Bounded optional waits: never let a slow selector hold the render open.
        try:
            page.wait_for_load_state("load", timeout=min(max(1, timeout) * 1000, 8000))
        except Exception:  # noqa: BLE001
            pass
        if media_wait_ms > 0:
            try:
                page.wait_for_selector(
                    "video, video-js, source, iframe",
                    state="attached",
                    timeout=min(int(media_wait_ms), max(1, timeout) * 1000),
                )
            except Exception:  # noqa: BLE001
                pass
        if settle_ms > 0:
            try:
                page.wait_for_timeout(int(settle_ms))
            except Exception:  # noqa: BLE001
                pass

        final_url = str(getattr(page, "url", "") or "")
        try:
            html_text = str(page.content() or "")
        except Exception:  # noqa: BLE001
            html_text = ""
        dom: dict = {}
        try:
            value = page.evaluate(DOM_COLLECT_JS)
            if isinstance(value, dict):
                dom = value
        except Exception:  # noqa: BLE001
            dom = {}
        if not final_url:
            final_url = str(dom.get("url") or url)
        return _assemble_result(
            final_url,
            html_text=html_text,
            dom=dom,
            response_records=records,
            max_candidates=max_candidates,
            backend="playwright",
        )
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
        if pw_context is not None:
            if entered_pw:
                try:
                    pw_context.__exit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass
            else:
                stop = getattr(pw_context, "stop", None)
                if callable(stop):
                    try:
                        stop()
                    except Exception:  # noqa: BLE001
                        pass


# --------------------------------------------------------------------------
# Obscura CLI backend (normal non-stealth build only)
# --------------------------------------------------------------------------

def _parse_obscura_eval(stdout: str) -> Optional[dict]:
    text = (stdout or "").strip()
    if not text:
        return None
    value: Any = None
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        start = text.find("{")
        if start == -1:
            return None
        try:
            value = json.loads(text[start:])
        except (ValueError, TypeError):
            return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    return value if isinstance(value, dict) else None


def _render_with_obscura(
    url: str,
    *,
    timeout: int,
    max_candidates: int,
    obscura_bin: Optional[str] = None,
    runner: Any = None,
) -> dict:
    binary = _require_obscura(obscura_bin)
    command = [
        binary,
        "fetch",
        url,
        "--eval",
        _OBSCURA_EVAL_JS,
        "--timeout",
        str(max(1, int(timeout))),
        "--quiet",
    ]
    # Deliberately no --stealth flag and no login/cookie/profile options.
    run = runner or subprocess.run
    try:
        proc = run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1, int(timeout)) + 15,
        )
    except subprocess.TimeoutExpired as exc:
        raise BrowserRenderError(f"Obscura timed out loading {url} after {timeout}s") from exc
    except Exception as exc:  # noqa: BLE001
        raise BrowserRenderError(f"could not run Obscura: {type(exc).__name__}: {_short(exc)}") from exc

    returncode = getattr(proc, "returncode", 0)
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    if returncode != 0:
        detail = _short(stderr or stdout or f"exit code {returncode}")
        raise BrowserRenderError(f"Obscura failed to render {url}: {detail}")
    dom = _parse_obscura_eval(stdout)
    if not isinstance(dom, dict):
        raise BrowserRenderError("Obscura returned no usable page data")
    final_url = str(dom.get("url") or url)
    resources = dom.get("resources") if isinstance(dom.get("resources"), list) else []
    return _assemble_result(
        final_url,
        html_text="",
        dom=dom,
        resource_urls=resources,
        max_candidates=max_candidates,
        backend="obscura",
    )


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------

def render_page(
    url: str,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    settle_ms: int = DEFAULT_SETTLE_MS,
    media_wait_ms: int = DEFAULT_MEDIA_WAIT_MS,
    max_candidates: int = 40,
    backend: Optional[str] = None,
    playwright_api: Any = None,
    browser_path: Optional[str] = None,
    obscura_bin: Optional[str] = None,
    obscura_runner: Any = None,
) -> dict:
    """Render a public page with an optional backend and return media candidates.

    Returns ``{"title", "final_url", "license_url", "needs_render",
    "render_reasons", "candidates", "rendered", "render_backend"}`` where
    ``candidates`` has the same shape as :func:`embed.extract_embedded`.

    ``backend`` is ``auto`` (default / ``SOURCE_ANYTHING_RENDER_BACKEND``),
    ``playwright`` or ``obscura``. Playwright is imported lazily; Obscura is an
    optional local CLI binary (``OBSCURA_BIN`` or PATH). Nothing is installed
    automatically, and no stealth, login, cookie, DRM or challenge bypass is
    attempted.
    """
    if not isinstance(url, str) or not _is_http_url(url):
        raise ValueError("URL must start with http:// or https://")
    url = url.strip()
    timeout = max(1, int(timeout or DEFAULT_TIMEOUT))
    settle_ms = max(0, int(settle_ms if settle_ms is not None else DEFAULT_SETTLE_MS))
    media_wait_ms = max(0, int(media_wait_ms if media_wait_ms is not None else DEFAULT_MEDIA_WAIT_MS))
    max_candidates = max(1, int(max_candidates or 40))
    chosen = _resolve_backend(backend, playwright_api=playwright_api, obscura_bin=obscura_bin)
    if chosen == "playwright":
        return _render_with_playwright(
            url,
            timeout=timeout,
            settle_ms=settle_ms,
            media_wait_ms=media_wait_ms,
            max_candidates=max_candidates,
            playwright_api=playwright_api,
            browser_path=browser_path,
        )
    return _render_with_obscura(
        url,
        timeout=timeout,
        max_candidates=max_candidates,
        obscura_bin=obscura_bin,
        runner=obscura_runner,
    )


# Short alias for callers that prefer a verb.
render = render_page


if __name__ == "__main__":  # pragma: no cover - tiny convenience CLI
    import argparse

    parser = argparse.ArgumentParser(description="Optional rendered media-candidate inspector (Playwright or Obscura).")
    parser.add_argument("url")
    parser.add_argument("--backend", choices=BACKENDS, default=None)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument("--json", action="store_true")
    cli_args = parser.parse_args()
    try:
        result = render_page(cli_args.url, backend=cli_args.backend, timeout=cli_args.timeout)
    except Exception as exc:  # noqa: BLE001
        print(f"browser_fetch: {exc}", file=sys.stderr)
        sys.exit(1)
    if cli_args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"# {result.get('title') or result.get('final_url')}")
        for candidate in result.get("candidates") or []:
            print(f"[{candidate.get('kind')}] {candidate.get('url')} ({candidate.get('source')})")

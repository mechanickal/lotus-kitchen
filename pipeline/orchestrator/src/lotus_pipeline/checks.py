"""Deterministic QA: preview checks before the founder sees a change, smoke checks after publish.

These run before (and independently of) the A4 judge and can fail a change on
their own. Production adds Playwright screenshots, link checks and axe; the
reference keeps the checks that need only HTTP and the theme's display rules.

Pages are compared as WordPress renders them: text is tag-stripped (scripts and
styles dropped), entity-decoded and whitespace-collapsed, and meta descriptions
are read from the parsed tag, so esc_html()/esc_attr() escaping (e.g. ' as
&#039;) never causes a false failure.

The live and preview renders of every affected page, and a word-level diff
between them, are also what the A4 judge reads: it compares before and after
instead of trusting the plan's description of the change.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import theme
from .catalog import Catalog
from .models import CheckResult
from .wp_client import WordPressClient

_TAGS = re.compile(r"<[^>]+>")
_NON_TEXT = re.compile(r"<(script|style)\b.*?</\1\s*>", re.S | re.I)
MAX_DIFF_LINES = 12


@dataclass
class RenderedPage:
    """One affected page as the founder would see it before (live) and after (preview)."""

    label: str
    url: str
    before: str
    after: str
    meta_before: str | None = None
    meta_after: str | None = None


@dataclass
class PreviewEvidence:
    pages: list[RenderedPage] = field(default_factory=list)
    diff: list[str] = field(default_factory=list)  # changed regions, computed by code


def page_text(body: str) -> str:
    return _collapse(html.unescape(_TAGS.sub(" ", _NON_TEXT.sub(" ", body))))


def meta_description(body: str) -> str | None:
    """Decoded content of the page's <meta name="description">, or None when there is none."""
    parser = _MetaDescriptionParser()
    parser.feed(body)
    return parser.content


def preview_checks(
    wp: WordPressClient,
    preview_url: str,
    ops: list[dict[str, Any]],
    catalog: Catalog,
    today: date,
    post_urls: dict[int, str],
) -> tuple[list[CheckResult], PreviewEvidence]:
    """Run D1-D5 against the staged preview. Returns the checks and the before/after evidence."""
    preview = wp.fetch(preview_url)
    live_page = wp.fetch(wp.site_url + "/")
    home = RenderedPage("home page", wp.site_url + "/", page_text(live_page.text), page_text(preview.text))
    live = wp.get_settings()
    settings_ops = [op for op in ops if op["op"] == "set_setting"]
    staged = {**live, **{op["key"]: op["to"] for op in settings_ops}}

    checks = [
        CheckResult("D1_preview_reachable", preview.status == 200, f"HTTP {preview.status}"),
        CheckResult(
            "D2_preview_private",
            "noindex" in preview.headers.get("x-robots-tag", "")
            and "no-store" in preview.headers.get("cache-control", ""),
            f"x-robots-tag={preview.headers.get('x-robots-tag')!r} cache-control={preview.headers.get('cache-control')!r}",
        ),
    ]
    missing, leaked = [], []
    for op in settings_ops:
        key = op["key"]
        shown = _visible(key, staged, catalog, today)
        if shown and shown not in home.after:
            missing.append(f"{key}={shown!r}")
        if key == "closure" and op["to"].strip() and not shown:
            missing.append("the new closure notice is hidden by closure_until")
        # The live site must still hold and show the value the changeset was planned against.
        still_shown = _visible(key, live, catalog, today)
        if live[key] != op["from"] or (still_shown and still_shown not in home.before):
            leaked.append(f"{key}={live[key]!r}")

    pages = [home]
    token = parse_qs(urlsplit(preview_url).query).get("lotus_preview", [""])[0]
    for op in ops:
        if op["op"] == "set_post_meta" and op["post_id"] in post_urls:
            url = post_urls[op["post_id"]]
            before, after = wp.fetch(url).text, wp.fetch(_with_query(url, f"lotus_preview={token}")).text
            page = RenderedPage(
                f"post {op['post_id']}",
                url,
                page_text(before),
                page_text(after),
                meta_description(before),
                meta_description(after),
            )
            pages.append(page)
            if page.meta_after != op["to"]:
                missing.append(f"meta description of post {op['post_id']}")

    unexpected, diff = _unexpected_changes(pages, ops, live, staged, catalog, today)
    checks += [
        CheckResult(
            "D3_change_visible_in_preview",
            not missing,
            "missing: " + ", ".join(missing) if missing else "all staged values render",
        ),
        CheckResult(
            "D4_live_site_unchanged",
            not leaked,
            "changed: " + ", ".join(leaked) if leaked else "live site still shows the old values",
        ),
        CheckResult(
            "D5_only_planned_text_changed",
            not unexpected,
            "unexpected: " + "; ".join(unexpected) if unexpected else "every changed word belongs to a planned value",
        ),
    ]
    return checks, PreviewEvidence(pages=pages, diff=diff)


def smoke_checks(
    wp: WordPressClient, ops: list[dict[str, Any]], catalog: Catalog, today: date, post_urls: dict[int, str]
) -> list[CheckResult]:
    """After publish: every changed value is stored (S2) and visible on the live site (S3)."""
    home = wp.fetch(wp.site_url + "/")
    text = page_text(home.text)
    live = wp.get_settings()
    not_stored, not_shown = [], []
    for op in ops:
        if op["op"] == "set_setting":
            shown = _visible(op["key"], live, catalog, today)
            if live[op["key"]] != op["to"]:
                not_stored.append(f"{op['key']}={op['to']!r}")
            elif shown and shown not in text:
                not_shown.append(f"{op['key']}={op['to']!r}")
        elif op["op"] == "set_post_meta" and op["post_id"] in post_urls:
            if wp.post_state(op["post_id"]).meta_desc != op["to"]:
                not_stored.append(f"meta description of post {op['post_id']}")
            elif meta_description(wp.fetch(post_urls[op["post_id"]]).text) != op["to"]:
                not_shown.append(f"meta description of post {op['post_id']}")
    return [
        CheckResult("S1_home_ok", home.status == 200, f"HTTP {home.status}"),
        CheckResult(
            "S2_values_stored", not not_stored, "missing: " + ", ".join(not_stored) if not_stored else "all stored"
        ),
        CheckResult(
            "S3_change_rendered",
            not not_shown,
            "page still shows the old value: " + ", ".join(not_shown) if not_shown else "all values live",
        ),
    ]


def _unexpected_changes(
    pages: list[RenderedPage],
    ops: list[dict[str, Any]],
    live: dict[str, str],
    staged: dict[str, str],
    catalog: Catalog,
    today: date,
) -> tuple[list[str], list[str]]:
    """Word-level diff of each page: removed words must come from a value being replaced, added
    words from a staged value (C2 "only that", decided by code). Also returns the diff lines."""
    removable, addable = set(), set()
    for key in catalog.live_keys:
        before, after = _visible(key, live, catalog, today), _visible(key, staged, catalog, today)
        if before != after:
            removable |= set((before or "").split())
            addable |= set((after or "").split())
    unexpected, lines = [], []
    for page in pages:
        old, new = page.before.split(), page.after.split()
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            removed, added = old[i1:i2], new[j1:j2]
            lines.append(f"{page.label}: {' '.join(removed) or '(nothing)'!r} -> {' '.join(added) or '(nothing)'!r}")
            if not set(removed) <= removable or not set(added) <= addable:
                unexpected.append(f"{page.label}: {' '.join(removed)!r} -> {' '.join(added)!r}")
        if page.meta_before != page.meta_after:
            lines.append(f"{page.label} meta description: {page.meta_before!r} -> {page.meta_after!r}")
            planned = {op["to"] for op in ops if op["op"] == "set_post_meta" and f"post {op['post_id']}" == page.label}
            if page.meta_after not in planned:
                unexpected.append(f"{page.label} meta description")
    return unexpected, lines[:MAX_DIFF_LINES]


class _MetaDescriptionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.content: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "meta" and values.get("name") == "description" and self.content is None:
            self.content = values.get("content") or ""


def _visible(key: str, settings: dict[str, str], catalog: Catalog, today: date) -> str | None:
    shown = theme.visible_text(key, settings, catalog, today)
    return _collapse(shown) if shown else None


def _collapse(value: str) -> str:
    return " ".join(value.split())


def _with_query(url: str, query: str) -> str:
    return f"{url}{'&' if '?' in url else '?'}{query}"

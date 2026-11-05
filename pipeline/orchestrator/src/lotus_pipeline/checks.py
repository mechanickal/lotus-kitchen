"""Deterministic QA: preview checks before the founder sees a change, smoke checks after publish.

These run before (and independently of) the A4 judge and can fail a change on
their own. Production adds Playwright screenshots, link checks and axe; the
reference keeps the checks that need only HTTP and the theme's display rules.

Pages are compared as WordPress renders them: text is tag-stripped, entity-decoded
and whitespace-collapsed, and meta descriptions are read from the parsed tag, so
esc_html()/esc_attr() escaping (e.g. ' as &#039;) never causes a false failure.
"""

from __future__ import annotations

import html
import re
from datetime import date
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import theme
from .catalog import Catalog
from .models import CheckResult
from .wp_client import WordPressClient

_TAGS = re.compile(r"<[^>]+>")
EXCERPT_CHARS = 1500


def page_text(body: str) -> str:
    return _collapse(html.unescape(_TAGS.sub(" ", body)))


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
) -> tuple[list[CheckResult], str]:
    """Run D1-D4 against the staged preview. Returns the checks and a text excerpt for the judge."""
    preview = wp.fetch(preview_url)
    text = page_text(preview.text)
    live_home = page_text(wp.fetch(wp.site_url + "/").text)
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
        if shown and shown not in text:
            missing.append(f"{key}={shown!r}")
        # The live site must still hold and show the value the changeset was planned against.
        still_shown = _visible(key, live, catalog, today)
        if live[key] != op["from"] or (still_shown and still_shown not in live_home):
            leaked.append(f"{key}={live[key]!r}")
    token = parse_qs(urlsplit(preview_url).query).get("lotus_preview", [""])[0]
    for op in ops:
        if op["op"] == "set_post_meta" and op["post_id"] in post_urls:
            page = wp.fetch(_with_query(post_urls[op["post_id"]], f"lotus_preview={token}")).text
            if meta_description(page) != op["to"]:
                missing.append(f"meta description of post {op['post_id']}")
    checks.append(
        CheckResult(
            "D3_change_visible_in_preview",
            not missing,
            "missing: " + ", ".join(missing) if missing else "all staged values render",
        )
    )
    checks.append(
        CheckResult(
            "D4_live_site_unchanged",
            not leaked,
            "changed: " + ", ".join(leaked) if leaked else "live site still shows the old values",
        )
    )
    return checks, text[:EXCERPT_CHARS]


def smoke_checks(
    wp: WordPressClient, ops: list[dict[str, Any]], catalog: Catalog, today: date, post_urls: dict[int, str]
) -> list[CheckResult]:
    """After publish: every changed value is stored and visible on the live site."""
    home = wp.fetch(wp.site_url + "/")
    text = page_text(home.text)
    live = wp.get_settings()
    missing = []
    for op in ops:
        if op["op"] == "set_setting":
            shown = _visible(op["key"], live, catalog, today)
            if live[op["key"]] != op["to"] or (shown and shown not in text):
                missing.append(f"{op['key']}={op['to']!r}")
        elif op["op"] == "set_post_meta" and op["post_id"] in post_urls:
            if meta_description(wp.fetch(post_urls[op["post_id"]]).text) != op["to"]:
                missing.append(f"meta description of post {op['post_id']}")
    return [
        CheckResult("S1_home_ok", home.status == 200, f"HTTP {home.status}"),
        CheckResult("S2_change_live", not missing, "missing: " + ", ".join(missing) if missing else "all values live"),
    ]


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

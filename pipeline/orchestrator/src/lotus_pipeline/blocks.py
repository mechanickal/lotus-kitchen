"""Gutenberg block markup: serialise allow-listed blocks and validate staged markup.

`serialize_blocks` turns the planner's flat block list into markup WordPress's
parse_blocks() understands. `validate_markup` implements the lotus/v1 rule for
upsert_post_blocks: only allow-listed blocks, no freeform HTML between blocks,
no <script> or <style> elements, no on* or style attributes, no "style" block
attribute and no javascript: URLs (the plugin's BlockPolicy enforces the same).
Markup is written on one line because the contract rejects control characters.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

from .canonical import FORBIDDEN_CHARS
from .catalog import url_is_allowed
from .schema import BLOCK_ALLOWLIST

# Shortcodes run plugin code, so only the theme's price shortcode may be emitted.
ALLOWED_SHORTCODE = re.compile(r'\[lotus_promo type="(lunch|brunch)"\]')
IMAGE_HOSTS: tuple[str, ...] = ()  # images must be same-site (relative) media URLs

_DELIMITER = re.compile(r"<!--\s+(/)?wp:([a-z][a-z0-9_-]*(?:/[a-z][a-z0-9_-]*)?)\s+(\{.*?\}\s+)?(/)?-->", re.S)
_SCRIPT = re.compile(r"<\s*script\b", re.I)
_EVENT_ATTR = re.compile(r"<[^>]*\son[a-z]+\s*=", re.I)
_STYLE_ATTR = re.compile(r"<[^>]*\sstyle\s*=", re.I)
_STYLE_ELEMENT = re.compile(r"<\s*style\b", re.I)
_JS_URL = re.compile(r"javascript\s*:", re.I)


class BlockError(ValueError):
    pass


def serialize_blocks(blocks: list[dict[str, Any]]) -> str:
    if not blocks:
        raise BlockError("at least one block is required")
    return "".join(_serialize(block, index) for index, block in enumerate(blocks))


def validate_markup(content: str) -> list[str]:
    """Reason codes for why `content` may not be staged (empty list = valid)."""
    reasons: list[str] = []
    stack: list[str] = []
    position = 0
    seen_block = False
    for match in _DELIMITER.finditer(content):
        if not stack and content[position : match.start()].strip():
            reasons.append("freeform_html")
        closing, name, attrs, self_closing = match.groups()
        full_name = name if "/" in name else f"core/{name}"
        seen_block = True
        if full_name not in BLOCK_ALLOWLIST:
            reasons.append(f"block_not_allowed:{full_name}")
        if attrs:
            reasons.extend(_attr_reasons(attrs))
        if closing:
            if not stack or stack[-1] != full_name:
                reasons.append("unbalanced_blocks")
            else:
                stack.pop()
        elif not self_closing:
            stack.append(full_name)
        position = match.end()
    if stack:
        reasons.append("unbalanced_blocks")
    if content[position:].strip():
        reasons.append("freeform_html")
    if not seen_block:
        reasons.append("no_blocks")
    if FORBIDDEN_CHARS.search(content):
        reasons.append("forbidden_characters")
    for pattern, reason in (
        (_SCRIPT, "script_not_allowed"),
        (_EVENT_ATTR, "event_handler_not_allowed"),
        (_STYLE_ATTR, "style_not_allowed"),
        (_STYLE_ELEMENT, "style_not_allowed"),
        (_JS_URL, "javascript_url_not_allowed"),
    ):
        if pattern.search(content):
            reasons.append(reason)
    return list(dict.fromkeys(reasons))


def _attr_reasons(attrs: str) -> list[str]:
    try:
        parsed = json.loads(attrs)
    except json.JSONDecodeError:
        return ["bad_block_attributes"]
    if not isinstance(parsed, dict):
        return ["bad_block_attributes"]
    return ["style_not_allowed"] if "style" in parsed else []


def _text(block: dict[str, Any], index: int, key: str = "text") -> str:
    value = block.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BlockError(f"blocks[{index}].{key}: required")
    if FORBIDDEN_CHARS.search(value):
        raise BlockError(f"blocks[{index}].{key}: control characters are not allowed")
    return html.escape(value, quote=False)


def _serialize(block: dict[str, Any], index: int) -> str:
    name = block.get("name")
    if name == "core/paragraph":
        return f"<!-- wp:paragraph --><p>{_text(block, index)}</p><!-- /wp:paragraph -->"
    if name == "core/heading":
        level = block.get("level") or 2
        if level not in (2, 3, 4):
            raise BlockError(f"blocks[{index}].level: must be 2, 3 or 4")
        attrs = "" if level == 2 else f' {{"level":{level}}}'
        return f'<!-- wp:heading{attrs} --><h{level} class="wp-block-heading">{_text(block, index)}</h{level}><!-- /wp:heading -->'
    if name == "core/list":
        items = block.get("items") or []
        if not items:
            raise BlockError(f"blocks[{index}].items: required")
        rendered = "".join(
            f"<!-- wp:list-item --><li>{_text({'text': item}, index)}</li><!-- /wp:list-item -->" for item in items
        )
        return f'<!-- wp:list --><ul class="wp-block-list">{rendered}</ul><!-- /wp:list -->'
    if name == "core/quote":
        cite = f"<cite>{_text(block, index, 'citation')}</cite>" if block.get("citation") else ""
        inner = f"<!-- wp:paragraph --><p>{_text(block, index)}</p><!-- /wp:paragraph -->"
        return f'<!-- wp:quote --><blockquote class="wp-block-quote">{inner}{cite}</blockquote><!-- /wp:quote -->'
    if name == "core/image":
        media_id, url = block.get("media_id"), block.get("url")
        if not isinstance(media_id, int) or not isinstance(url, str) or not url_is_allowed(url, IMAGE_HOSTS):
            raise BlockError(f"blocks[{index}]: images need a media_id and a same-site url")
        alt = html.escape(block.get("alt") or "", quote=True)
        src = html.escape(url, quote=True)
        return (
            f'<!-- wp:image {{"id":{media_id}}} --><figure class="wp-block-image">'
            f'<img src="{src}" alt="{alt}" class="wp-image-{media_id}"/></figure><!-- /wp:image -->'
        )
    if name == "core/shortcode":
        text = block.get("text") or ""
        if not ALLOWED_SHORTCODE.fullmatch(text):
            raise BlockError(f'blocks[{index}].text: only [lotus_promo type="lunch|brunch"] is allowed')
        return f"<!-- wp:shortcode -->{text}<!-- /wp:shortcode -->"
    if name == "core/separator":
        return '<!-- wp:separator --><hr class="wp-block-separator has-alpha-channel-opacity"/><!-- /wp:separator -->'
    raise BlockError(f"blocks[{index}].name: {name!r} is not an allow-listed block")

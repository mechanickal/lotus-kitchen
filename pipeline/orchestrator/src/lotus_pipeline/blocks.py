"""Gutenberg block markup: serialise allow-listed blocks and validate staged markup.

`serialize_blocks` turns the planner's flat block list into markup WordPress's
parse_blocks() understands; text is escaped, including "[" and "]", so planner
text can never become a shortcode. `validate_markup` implements the lotus/v1
rules for upsert_post_blocks, the same ones as the plugin's BlockPolicy: only
allow-listed blocks, each holding only the tags its type produces, no freeform
HTML between blocks, no on* or style attributes, no style/className/anchor
block attributes, only WordPress's own class names, only the theme's
[lotus_promo] shortcode, and only same-site URLs (BlockPolicy also allows
absolute URLs on the site's host and links to the catalog's booking hosts,
which the orchestrator never writes). Markup is written on one line because
the contract rejects control characters.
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
# The HTML each block may hold itself (inner blocks are checked on their own), as in BlockPolicy.
BLOCK_TAGS: dict[str, frozenset[str]] = {
    "core/heading": frozenset({"h2", "h3", "h4", "a", "strong", "em", "br"}),
    "core/paragraph": frozenset({"p", "a", "strong", "em", "br"}),
    "core/list": frozenset({"ul", "ol"}),
    "core/list-item": frozenset({"li", "a", "strong", "em", "br"}),
    "core/quote": frozenset({"blockquote", "p", "cite", "br"}),
    "core/image": frozenset({"figure", "img", "figcaption", "a"}),
    "core/shortcode": frozenset(),
    "core/separator": frozenset({"hr"}),
}
FORBIDDEN_BLOCK_ATTRIBUTES = ("style", "className", "anchor")
URL_ATTRIBUTES = frozenset({"href", "src", "srcset", "cite", "action", "formaction", "poster", "xlink:href"})

_DELIMITER = re.compile(r"<!--\s+(/)?wp:([a-z][a-z0-9_-]*(?:/[a-z][a-z0-9_-]*)?)\s+(\{.*?\}\s+)?(/)?-->", re.S)
_SCRIPT = re.compile(r"<\s*script\b", re.I)
_EVENT_ATTR = re.compile(r"<[^>]*\son[a-z]+\s*=", re.I)
_STYLE_ATTR = re.compile(r"<[^>]*\sstyle\s*=", re.I)
_STYLE_ELEMENT = re.compile(r"<\s*style\b", re.I)
_JS_URL = re.compile(r"javascript\s*:", re.I)
_TAG = re.compile(r"<\s*([a-zA-Z][a-zA-Z0-9-]*)([^>]*)>")
_ATTRIBUTE = re.compile(r"""([^\s=/>"']+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?""")
_CLASS_NAME = re.compile(r"(wp-|has-|size-|align)[a-z0-9-]*")
_SHORTCODE = re.compile(r"\[/?[A-Za-z0-9_-]+(?=[\s\]/])[^\]]*\]?")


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
        between = content[position : match.start()]
        if stack:
            reasons.extend(_html_reasons(stack[-1], between))
        elif between.strip():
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
    return [
        "style_not_allowed" if name == "style" else f"block_attribute_not_allowed:{name}"
        for name in FORBIDDEN_BLOCK_ATTRIBUTES
        if name in parsed
    ]


def _html_reasons(block: str, markup: str) -> list[str]:
    """Rules for the HTML a block holds itself: its tags, class names, URLs and shortcodes."""
    reasons = []
    allowed = BLOCK_TAGS.get(block, frozenset())
    if block == "core/shortcode" and not ALLOWED_SHORTCODE.fullmatch(markup.strip()):
        reasons.append("shortcode_not_allowed")
    if any(not ALLOWED_SHORTCODE.fullmatch(code) for code in _SHORTCODE.findall(markup)):
        reasons.append("shortcode_not_allowed")
    for tag in _TAG.finditer(markup):
        name = tag.group(1).lower()
        if name not in allowed:
            reasons.append(f"tag_not_allowed:{name}")
        for attribute in _ATTRIBUTE.finditer(tag.group(2)):
            key = attribute.group(1).lower()
            value = html.unescape(next((v for v in attribute.groups()[1:] if v is not None), ""))
            if key == "class" and not all(_CLASS_NAME.fullmatch(token) for token in value.split()):
                reasons.append("class_not_allowed")
            elif key in URL_ATTRIBUTES and not all(
                url_is_allowed(url.strip().split(" ")[0], IMAGE_HOSTS) for url in value.split(",")
            ):
                reasons.append("url_not_allowed")
    return reasons


def _text(block: dict[str, Any], index: int, key: str = "text") -> str:
    value = block.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BlockError(f"blocks[{index}].{key}: required")
    if FORBIDDEN_CHARS.search(value):
        raise BlockError(f"blocks[{index}].{key}: control characters are not allowed")
    # Brackets as entities: they read the same, but WordPress never parses them as a shortcode.
    return html.escape(value, quote=False).replace("[", "&#91;").replace("]", "&#93;")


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

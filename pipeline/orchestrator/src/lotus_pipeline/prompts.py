"""Prompt templates (docs/ai-agency/prompts/*.md) and spotlighting of untrusted text.

Each prompt file's first ```text block is the template. Supported syntax:
{{var}} / {{a.b}}, {{> _shared}} partials and {{#list}}...{{/list}} sections.
Rendering is strict: an unknown variable is an error, not an empty string.
Sections and variables are substituted in one pass, so text inserted from a
value (a few-shot example's founder message, say) is never re-read as template
syntax: "{{secret}}" in founder text stays literal.

Spotlighting: untrusted text is wrapped in <untrusted source="..."> tags, and
any (closing) untrusted tag inside the payload is neutralised so the payload
cannot end the block early and smuggle instructions after it. Every string
substituted into a template is neutralised the same way; only text already
produced by `spotlight()` passes through verbatim.
"""

from __future__ import annotations

import hashlib
import re
from collections import ChainMap
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from . import paths

_TEXT_BLOCK = re.compile(r"```text\n(.*?)\n```", re.S)
_PARTIAL = re.compile(r"\{\{>\s*([\w-]+)\s*\}\}")
# A section {{#name}}...{{/name}} (groups 1-2) or a variable {{name}} (group 3).
_TOKEN = re.compile(r"\{\{#([\w.]+)\}\}(.*?)\{\{/\1\}\}|\{\{\s*([\w.]+)\s*\}\}", re.S)
_UNTRUSTED_TAG = re.compile(r"<(\s*/?\s*untrusted)", re.I)
_SOURCE = re.compile(r"[a-z0-9_]+")
_IDENT = re.compile(r"[A-Za-z0-9_-]+")
MAX_PARTIAL_DEPTH = 3


class PromptError(ValueError):
    pass


class Spotlit(str):
    """Text already wrapped and neutralised by `spotlight()`."""


def neutralize(text: str) -> str:
    return _UNTRUSTED_TAG.sub(r"&lt;\1", text)


def spotlight(text: str, source: str, ident: str | None = None) -> Spotlit:
    if not _SOURCE.fullmatch(source) or (ident is not None and not _IDENT.fullmatch(ident)):
        raise PromptError("spotlight source/id must be simple identifiers")
    attrs = f' source="{source}"' + (f' id="{ident}"' if ident else "")
    return Spotlit(f"<untrusted{attrs}>\n{neutralize(text)}\n</untrusted>")


class PromptLibrary:
    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory or paths.prompts_dir())

    def template(self, name: str) -> str:
        return _first_text_block(self.directory / f"{name}.md")

    def render(self, name: str, context: Mapping[str, Any]) -> str:
        return render(self.template(name), context, self.template)

    def version(self, name: str) -> str:
        """Short SHA-256 of the template with its partials expanded: changes whenever the prompt does."""
        return hashlib.sha256(expand_partials(self.template(name), self.template).encode("utf-8")).hexdigest()[:16]


def render(template: str, context: Mapping[str, Any], partial_loader=None) -> str:
    return _render_body(expand_partials(template, partial_loader), context)


def expand_partials(template: str, partial_loader=None) -> str:
    text = template
    for _ in range(MAX_PARTIAL_DEPTH):
        if not _PARTIAL.search(text):
            return text
        if partial_loader is None:
            raise PromptError("template uses partials but no loader was given")
        text = _PARTIAL.sub(lambda m: partial_loader(m.group(1)), text)
    if _PARTIAL.search(text):
        raise PromptError("partials nested too deeply")
    return text


def _render_body(text: str, context: Mapping[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        section, body, variable = match.groups()
        if variable is not None:
            return _format(_lookup(context, variable), variable)
        value = _lookup(context, section)
        if isinstance(value, list):
            return "".join(_render_body(body, ChainMap(item, context)) for item in value)
        return _render_body(body, context) if value else ""

    return _TOKEN.sub(replace, text)


def _lookup(context: Mapping[str, Any], dotted: str) -> Any:
    value: Any = context
    for part in dotted.split("."):
        if isinstance(value, Mapping) and part in value:
            value = value[part]
        else:
            raise PromptError(f"prompt variable {{{{{dotted}}}}} is not set")
    return value


def _format(value: Any, name: str) -> str:
    if isinstance(value, Spotlit):
        return str(value)
    if isinstance(value, str):
        return neutralize(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise PromptError(f"prompt variable {{{{{name}}}}} must be text, got {type(value).__name__}")


@cache
def _first_text_block(path: Path) -> str:
    match = _TEXT_BLOCK.search(path.read_text(encoding="utf-8"))
    if not match:
        raise PromptError(f"{path.name}: no ```text block")
    return match.group(1)

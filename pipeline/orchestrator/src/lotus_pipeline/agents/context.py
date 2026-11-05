"""A2 Context: where does the request's subject live on the site, and what is it now?

The model's only job here is multi-query rewriting ("lunch deal" -> "weekday
lunch promo price"). Retrieval, live reads and citations are code, so every
location in Targets is backed by a retrieval hit or a live tool read
(cite-or-abstain by construction) and the model cannot invent a target.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..catalog import Catalog
from ..config import Tenant
from ..llm import Provider
from ..models import ChangeRequest, ContentTarget, InventoryTarget, SettingTarget, Targets, structured_call, to_dict
from ..prompts import PromptLibrary, Spotlit, spotlight
from ..retrieval import catalog_index, inventory_index, search_many
from ..schema import CONTEXT_SCHEMA
from ..wp_client import WordPressClient

TOP_SETTINGS = 8
MAX_CONTENT = 5
MIN_INVENTORY_SCORE = 1.5
EXCERPT_CHARS = 200
CONTENT_INTENTS = frozenset({"update_meta_description", "fix_link", "replace_image"})
NO_SETTING_INTENTS = frozenset({"publish_post", "other"}) | CONTENT_INTENTS
_PLURAL = re.compile(r"\b(all|every|each|both|pages|posts)\b", re.I)
_QUESTION = (
    "Where does the subject of this change request appear on the site, and what is its current value? "
    "In this call do step 1 only: return your three search queries. The orchestrator runs steps 2-5 "
    "with the read tools and attaches the citations."
)


class ContextAgent:
    def __init__(
        self,
        provider: Provider,
        prompts: PromptLibrary,
        catalog: Catalog,
        inventory: dict[str, Any],
        wp: WordPressClient,
        tenant: Tenant,
    ):
        self._provider = provider
        self._prompts = prompts
        self._wp = wp
        self._tenant = tenant
        self._settings_index = catalog_index(catalog)
        self._inventory_index = inventory_index(inventory)

    def rewrite(self, request: ChangeRequest, text: str, cr_id: str) -> tuple[list[str], bool, bool]:
        """Returns (queries, injection_suspected, repaired)."""
        # Trusted instructions plus the (already spotlighted) structured request.
        question = Spotlit(
            _QUESTION + "\n" + spotlight(json.dumps(to_dict(request), ensure_ascii=False), "change_request")
        )
        system = self._prompts.render(
            "a2-context",
            {"tenant": {"name": self._tenant.name, "site_url": self._tenant.site_url}, "question": question},
        )
        result = structured_call(
            self._provider,
            agent="context",
            system=system,
            user=spotlight(text, "founder_text", cr_id),
            schema=CONTEXT_SCHEMA,
            prompt_version=self._prompts.version("a2-context"),
        )
        return result.data["queries"], result.data["injection_suspected"], result.repaired

    def resolve(self, request: ChangeRequest, text: str, cr_id: str) -> Targets:
        rewrites, injection, repaired = self.rewrite(request, text, cr_id)
        queries = list(dict.fromkeys([text, *rewrites]))
        live = self._wp.get_settings()
        settings = []
        for rank, doc_id in enumerate(search_many(self._settings_index, queries, TOP_SETTINGS), start=1):
            key = doc_id.split(":", 1)[1]
            settings.append(
                SettingTarget(key=key, live_value=live.get(key, ""), rank=rank, cite=[doc_id, "tool:get_settings#1"])
            )
        content = self._content(queries, request)
        targets = Targets(
            queries=queries,
            settings=settings,
            content=content,
            hardcoded=self._hardcoded(queries),
            live_settings=live,
            injection_suspected=injection,
            repaired=repaired,
        )
        targets.ambiguous = _ambiguity(request, targets)
        return targets

    def _content(self, queries: list[str], request: ChangeRequest) -> list[ContentTarget]:
        target = request.entities.get("target")
        searches = [*queries, target] if isinstance(target, str) else queries
        refs = {}
        for query in searches:
            for ref in self._wp.search_content(query):
                refs.setdefault(ref.post_id, (ref, query))
        found = []
        for post_id, (ref, query) in list(refs.items())[:MAX_CONTENT]:
            post = self._wp.get_post(post_id)
            found.append(
                ContentTarget(
                    post_id=post_id,
                    type=post.subtype,
                    title=post.title,
                    url=post.url or ref.url,
                    excerpt=_excerpt(post.text, query),
                    meta_desc=post.meta_desc,
                    latest_revision=post.latest_revision,
                    cite=[f"post:{post_id}", f"tool:search_content:{query[:40]}", f"tool:get_post#{post_id}"],
                )
            )
        return found

    def _hardcoded(self, queries: list[str]) -> list[InventoryTarget]:
        hits: dict[str, InventoryTarget] = {}
        for query in queries:
            for doc_id, score in self._inventory_index.search(query, 3):
                if score >= MIN_INVENTORY_SCORE and doc_id not in hits:
                    meta = self._inventory_index.documents[doc_id].meta
                    hits[doc_id] = InventoryTarget(
                        region_id=doc_id.split(":", 1)[1],
                        path=meta["path"],
                        template=meta["template"],
                        tier=meta["tier"],
                        text=meta["text"],
                        cite=[doc_id],
                    )
        return list(hits.values())


def _ambiguity(request: ChangeRequest, targets: Targets) -> str | None:
    """README 2.8: more than one candidate or zero matches for the thing to change."""
    if request.intent in CONTENT_INTENTS:
        target = str(request.entities.get("target") or "")
        if not targets.content:
            return f"no page or post matches {target!r}"
        if len(targets.content) > 1 and not _PLURAL.search(target):
            return f"{len(targets.content)} pages or posts match {target!r}"
        return None
    if request.intent not in NO_SETTING_INTENTS and not targets.settings:
        return "no setting matches the request"
    return None


def _excerpt(text: str, query: str) -> str:
    lowered = text.lower()
    positions = [lowered.find(term) for term in query.lower().split() if term in lowered]
    start = max(min(positions) - EXCERPT_CHARS // 4, 0) if positions else 0
    return text[start : start + EXCERPT_CHARS]

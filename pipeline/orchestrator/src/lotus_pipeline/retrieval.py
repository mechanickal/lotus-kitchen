"""Lexical retrieval for the Context agent and few-shot selection for Intake.

Production uses hybrid search (BM25 + pgvector) with RLS per tenant (README
section 5.2). This reference keeps the lexical half in pure Python: BM25 plus a
bonus for exact synonym phrases, fused across the agent's query rewrites with
reciprocal rank fusion. It is deterministic, so recall@k is measurable offline.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths
from .catalog import Catalog
from .intents import check_intake
from .schema import INTAKE_SCHEMA, validate

_TOKEN = re.compile(r"[a-z0-9$]+(?:[.:][0-9]+)*")
STOPWORDS = frozenset(
    "a an the to and or of for on in at by with from our we re is are be it its this that these those now"
    " please change make set update can you your i me my should would will just all new want get go so up"
    " as also us there here".split()
)
PHRASE_BONUS = 1.5
RRF_K = 60


def tokenize(text: str) -> list[str]:
    tokens = []
    for token in _TOKEN.findall(text.lower().replace("’", "'")):
        if token in STOPWORDS:
            continue
        if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        tokens.append(token)
    return tokens


@dataclass(frozen=True)
class Document:
    id: str
    text: str
    phrases: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


class LexicalIndex:
    """Okapi BM25 over short documents, plus a bonus per synonym phrase found verbatim."""

    def __init__(self, documents: list[Document], k1: float = 1.2, b: float = 0.75):
        self.documents = {doc.id: doc for doc in documents}
        self._terms = {doc.id: Counter(tokenize(doc.text)) for doc in documents}
        self._phrases = {doc.id: [tokenize(phrase) for phrase in doc.phrases] for doc in documents}
        self._avg_len = sum(sum(c.values()) for c in self._terms.values()) / max(len(documents), 1)
        frequency = Counter(term for counts in self._terms.values() for term in counts)
        n = len(documents)
        self._idf = {term: math.log(1 + (n - df + 0.5) / (df + 0.5)) for term, df in frequency.items()}
        self._k1, self._b = k1, b

    def search(self, query: str, k: int = 8) -> list[tuple[str, float]]:
        query_terms = tokenize(query)
        scored = []
        for doc_id, counts in self._terms.items():
            score = self._bm25(query_terms, counts) + PHRASE_BONUS * self._phrase_hits(query_terms, doc_id)
            if score > 0:
                scored.append((doc_id, round(score, 4)))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:k]

    def _bm25(self, query_terms: list[str], counts: Counter[str]) -> float:
        length = sum(counts.values())
        score = 0.0
        for term in set(query_terms):
            tf = counts.get(term, 0)
            if tf:
                norm = tf + self._k1 * (1 - self._b + self._b * length / self._avg_len)
                score += self._idf[term] * tf * (self._k1 + 1) / norm
        return score

    def _phrase_hits(self, query_terms: list[str], doc_id: str) -> int:
        return sum(
            1
            for phrase in self._phrases[doc_id]
            if phrase and any(query_terms[i : i + len(phrase)] == phrase for i in range(len(query_terms)))
        )


def fuse(rankings: list[list[str]], k: int = RRF_K) -> list[str]:
    """Reciprocal rank fusion of several ranked id lists."""
    scores: Counter[str] = Counter()
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking):
            scores[doc_id] += 1.0 / (k + rank + 1)
    return [doc_id for doc_id, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))]


def search_many(index: LexicalIndex, queries: list[str], k: int = 8) -> list[str]:
    return fuse([[doc_id for doc_id, _ in index.search(query, k)] for query in queries])[:k]


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    return len(relevant & set(ranked[:k])) / len(relevant) if relevant else 1.0


def catalog_index(catalog: Catalog) -> LexicalIndex:
    documents = []
    for key in catalog.live_keys:
        setting = catalog.settings[key]
        text = " ".join([key.replace("_", " "), setting.label, *setting.synonyms])
        documents.append(Document(id=f"settings:{key}", text=text, phrases=(setting.label, *setting.synonyms)))
    return LexicalIndex(documents)


def load_inventory(path: Path | None = None, *, tenant: str | None = None) -> dict[str, Any]:
    """Load from an explicit path or from a tenant's bundle; one of the two is required."""
    if path is None:
        if tenant is None:
            raise TypeError("load_inventory needs a path or tenant=")
        path = paths.inventory_path(tenant)
    inventory = json.loads(Path(path).read_text(encoding="utf-8"))
    if tenant is not None and inventory.get("tenant") != tenant:
        raise ValueError(f"{path} belongs to tenant {inventory.get('tenant')!r}, not {tenant!r}")
    return inventory


def inventory_index(inventory: dict[str, Any]) -> LexicalIndex:
    """Index the hard-coded (Tier 2) regions, so the planner knows what it must not edit."""
    regions = [
        (route["path"], route.get("template", ""), region)
        for route in inventory.get("routes", [])
        for region in route.get("regions", [])
    ]
    regions += [("*", region.get("template", ""), region) for region in inventory.get("global_regions", [])]
    documents = []
    for path, template, region in regions:
        if region.get("tier") != 2:
            continue
        hardcoded = region.get("hardcoded", [])
        strings = [hardcoded] if isinstance(hardcoded, str) else list(hardcoded)
        description = " | ".join(filter(None, [*strings, region.get("notes", "")]))
        where = "homepage home page front page" if path == "/" else path
        text = " ".join([region["id"].replace("-", " "), description, where])
        meta = {"path": path, "template": template, "tier": 2, "text": description}
        documents.append(Document(id=f"inventory:{region['id']}", text=text, meta=meta))
    return LexicalIndex(documents)


@dataclass(frozen=True)
class Example:
    case_id: str
    input: str
    output: dict[str, Any]
    now: str | None = None  # when the founder sent it: relative dates ("this Sunday") resolve against it

    def prompt_input(self) -> str:
        """The founder's message as the model sees it in a few-shot example, with its date if known."""
        if not self.now:
            return self.input
        return f"(sent {datetime.fromisoformat(self.now):%a %d %b %Y}) {self.input}"


class EpisodicMemory:
    """Approved past requests, used as dynamic few-shot examples for A0 (kNN by BM25).

    Seeded from episodic-seed.jsonl, which shares no request with the golden eval
    set, and grown with every request that goes live. Each example must pass the
    intake schema and checks, so the model is never shown an incomplete answer.
    """

    def __init__(self, examples: list[Example]):
        self.examples: dict[str, Example] = {}
        for example in examples:
            self.add(example)

    @classmethod
    def from_seed(cls, path: Path | None = None, *, tenant: str | None = None) -> EpisodicMemory:
        """Seed from an explicit path or from a tenant's bundle; one of the two is required.
        Few-shot examples only ever come from the same tenant's own past requests."""
        if path is None:
            if tenant is None:
                raise TypeError("EpisodicMemory.from_seed needs a path or tenant=")
            path = paths.episodic_seed_path(tenant)
        examples = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                examples.append(Example(row["id"], row["input"], row["output"], row.get("now")))
        return cls(examples)

    def add(self, example: Example) -> None:
        errors = validate(example.output, INTAKE_SCHEMA) or check_intake(example.output)
        if errors:
            raise ValueError(f"few-shot example {example.case_id} is not a valid intake answer: {errors[:3]}")
        self.examples[example.case_id] = example
        self._index = LexicalIndex([Document(id=e.case_id, text=e.input) for e in self.examples.values()])

    def nearest(self, text: str, k: int = 4) -> list[Example]:
        return [self.examples[doc_id] for doc_id, _ in self._index.search(text, k)]

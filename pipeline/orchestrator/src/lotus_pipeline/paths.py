"""Where the shared design artefacts live (prompts, RAG seed data, eval fixtures).

The orchestrator reads the same files the architecture proposal publishes under
docs/ai-agency/, so prompts and the settings catalog have one source of truth.
Both locations can be overridden for an installed (non-editable) package.
"""

from __future__ import annotations

import os
from pathlib import Path

DOCS_ENV = "LOTUS_DOCS_DIR"
FIXTURES_ENV = "LOTUS_FIXTURES_DIR"
DEFAULT_TENANT = "lotus-kitchen"

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # pipeline/orchestrator


def docs_dir() -> Path:
    """Return docs/ai-agency, from $LOTUS_DOCS_DIR or by walking up from this file."""
    override = os.environ.get(DOCS_ENV)
    if override:
        return Path(override)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "docs" / "ai-agency"
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(f"docs/ai-agency not found; set {DOCS_ENV}")


def prompts_dir() -> Path:
    return docs_dir() / "prompts"


def rag_dir(tenant: str = DEFAULT_TENANT) -> Path:
    return docs_dir() / "rag" / tenant


def catalog_path(tenant: str = DEFAULT_TENANT) -> Path:
    return rag_dir(tenant) / "settings-catalog.json"


def inventory_path(tenant: str = DEFAULT_TENANT) -> Path:
    return rag_dir(tenant) / "site-inventory.json"


def golden_path(tenant: str = DEFAULT_TENANT) -> Path:
    return rag_dir(tenant) / "golden-requests.jsonl"


def brand_voice_path(tenant: str = DEFAULT_TENANT) -> Path:
    return rag_dir(tenant) / "brand-voice.md"


def episodic_seed_path(tenant: str = DEFAULT_TENANT) -> Path:
    return rag_dir(tenant) / "episodic-seed.jsonl"


def fixtures_dir() -> Path:
    override = os.environ.get(FIXTURES_ENV)
    return Path(override) if override else _PACKAGE_ROOT / "evals" / "fixtures"

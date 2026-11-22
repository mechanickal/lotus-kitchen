"""Where the shared design artefacts live (prompts, tenant bundles, the tenant registry, eval fixtures).

The orchestrator reads the same files the architecture proposal publishes under
docs/ai-agency/, so prompts and each tenant's settings catalog have one source of truth.
Both locations can be overridden for an installed (non-editable) package.

Every per-tenant path takes the tenant id explicitly. There is no default tenant: code that
forgets to say which client it works for fails loudly instead of quietly using Lotus Kitchen's
data (docs/ai-agency/MULTI-SITE.md, principle 2).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DOCS_ENV = "LOTUS_DOCS_DIR"
FIXTURES_ENV = "LOTUS_FIXTURES_DIR"
REGISTRY_ENV = "LOTUS_TENANT_REGISTRY"

# Tenant and site ids become directory names and URL segments, so they are plain slugs.
TENANT_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # pipeline/orchestrator


def check_tenant_id(tenant: str) -> str:
    if not isinstance(tenant, str) or not TENANT_ID.fullmatch(tenant):
        raise ValueError(f"tenant id must be a lowercase slug (a-z, 0-9, '-'), got {tenant!r}")
    return tenant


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


def registry_path() -> Path:
    """The tenant registry (no secrets in it): $LOTUS_TENANT_REGISTRY or docs/ai-agency/tenants.json."""
    override = os.environ.get(REGISTRY_ENV)
    return Path(override) if override else docs_dir() / "tenants.json"


def rag_dir(tenant: str) -> Path:
    """A tenant's bundle: settings catalog, site inventory, brand kit, few-shot seed, golden set."""
    return docs_dir() / "rag" / check_tenant_id(tenant)


def catalog_path(tenant: str) -> Path:
    return rag_dir(tenant) / "settings-catalog.json"


def inventory_path(tenant: str) -> Path:
    return rag_dir(tenant) / "site-inventory.json"


def golden_path(tenant: str) -> Path:
    return rag_dir(tenant) / "golden-requests.jsonl"


def brand_voice_path(tenant: str) -> Path:
    return rag_dir(tenant) / "brand-voice.md"


def episodic_seed_path(tenant: str) -> Path:
    return rag_dir(tenant) / "episodic-seed.jsonl"


def fixtures_dir() -> Path:
    override = os.environ.get(FIXTURES_ENV)
    return Path(override) if override else _PACKAGE_ROOT / "evals" / "fixtures"

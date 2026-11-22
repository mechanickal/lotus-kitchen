"""A tenant's knowledge bundle: what the agents know about one client's site.

docs/ai-agency/rag/<tenant>/
  settings-catalog.json   Tier 0 settings and their validation rules       (required)
  site-inventory.json     what is editable where, and the Tier 2 regions    (required)
  brand-voice.md          the brand kit the QA judge checks copy against    (required)
  episodic-seed.jsonl     past approved requests: the few-shot pool         (required, may be empty)
  golden-requests.jsonl   the tenant's eval set                             (optional)

Every file names its tenant (or lives in its folder), and loading checks that, so one
client's catalog or examples can never end up in another client's prompts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import paths
from ..catalog import Catalog
from ..retrieval import EpisodicMemory, load_inventory


@dataclass
class TenantBundle:
    tenant_id: str
    catalog: Catalog
    inventory: dict[str, Any]
    brand_kit: str
    memory: EpisodicMemory
    directory: Path

    @classmethod
    def load(cls, tenant_id: str, directory: Path | None = None) -> TenantBundle:
        directory = Path(directory or paths.rag_dir(tenant_id))
        if not directory.is_dir():
            raise FileNotFoundError(f"{tenant_id}: no bundle at {directory}")
        return cls(
            tenant_id=tenant_id,
            catalog=Catalog.load(directory / "settings-catalog.json", tenant=tenant_id),
            inventory=load_inventory(directory / "site-inventory.json", tenant=tenant_id),
            brand_kit=(directory / "brand-voice.md").read_text(encoding="utf-8"),
            memory=EpisodicMemory.from_seed(directory / "episodic-seed.jsonl"),
            directory=directory,
        )

    @property
    def golden_path(self) -> Path | None:
        path = self.directory / "golden-requests.jsonl"
        return path if path.exists() else None

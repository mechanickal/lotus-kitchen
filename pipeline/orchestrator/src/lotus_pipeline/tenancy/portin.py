"""The port-in contract: what a new (or migrated) client must look like before the pipeline runs it.

The porting-in feature (bringing an existing site and its data into the agency) produces three
things. This module checks them, all at once, and lists every problem instead of stopping at the
first, so a port can be fixed in one pass:

  1. a registry entry   (a tenants.json "tenants" item; see registry.parse_record)
  2. a tenant bundle    (docs/ai-agency/rag/<tenant>/; see bundle.py)
  3. a secrets pair     (in the vault, unique to this site)

Plus, on the WordPress side, the lotus/v1 plugin with LOTUS_PIPELINE_SECRET, LOTUS_APPROVAL_SECRET
and LOTUS_SITE_ID (= the entry's site.site_id) in wp-config.php. `check_site` probes that live.

  python -m lotus_pipeline tenants check <tenant>          # registry + bundle + secrets
  python -m lotus_pipeline tenants check <tenant> --site   # ...and a signed read of the live site
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import paths
from ..catalog import Catalog
from ..models import AgentOutputError
from .bundle import TenantBundle
from .registry import RegistryError, TenantRegistry, parse_record
from .vault import SecretsVault, VaultError, check_unshared

REQUIRED_FILES = ("settings-catalog.json", "site-inventory.json", "brand-voice.md", "episodic-seed.jsonl")


@dataclass
class PortInReport:
    tenant_id: str
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def lines(self) -> list[str]:
        head = f"{self.tenant_id}: {'ready' if self.ok else f'{len(self.problems)} problem(s)'}"
        return [head, *(f"  x {p}" for p in self.problems), *(f"  - {n}" for n in self.notes)]


def check_port_in(
    entry: dict[str, Any] | str,
    *,
    registry: TenantRegistry,
    bundle_dir: Path | None = None,
    vault: SecretsVault | None = None,
) -> PortInReport:
    """Check a tenant against the contract. `entry` is a raw registry item, or the id of one already listed."""
    if isinstance(entry, str):
        tid = entry
        try:
            record = registry.get(tid)
        except LookupError as exc:
            return PortInReport(tid, [str(exc)])
        merged = registry
    else:
        tid = str(entry.get("tenant_id", "?"))
        try:
            record = parse_record(entry)
            merged = registry.with_record(record)  # no shared site id, URL or sender with existing tenants
        except RegistryError as exc:
            return PortInReport(tid, [f"registry entry: {exc}"])
    report = PortInReport(tid)

    directory = Path(bundle_dir or paths.rag_dir(tid))
    missing = [name for name in REQUIRED_FILES if not (directory / name).is_file()]
    if missing:
        report.problems.append(f"bundle {directory}: missing {', '.join(missing)}")
    else:
        _check_bundle(tid, directory, report)

    if vault is not None:
        try:
            vault.secrets_for(tid)
            check_unshared(vault, [t for t in merged.ids() if _has_secrets(vault, t)])
        except VaultError as exc:
            report.problems.append(f"secrets: {exc}")
    else:
        report.notes.append("secrets not checked (no vault given)")
    if record.status != "active":
        report.notes.append(f"status is {record.status}: the gateway will refuse this tenant until it is active")
    if not record.tenant.staff_member_ids:
        report.notes.append("no staff assigned: requests routed to agency review will wait for someone to be assigned")
    return report


def check_site(wp: Any, report: PortInReport) -> None:
    """A signed read of the live site: proves the plugin is installed and the pipeline secret matches."""
    try:
        settings = wp.get_settings()
    except Exception as exc:  # any failure here is a port-in problem to report, not a crash
        report.problems.append(f"site: signed read failed ({type(exc).__name__}: {exc})")
        return
    report.notes.append(f"site: signed read ok, {len(settings)} settings")


def _check_bundle(tid: str, directory: Path, report: PortInReport) -> None:
    try:
        bundle = TenantBundle.load(tid, directory)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, AgentOutputError) as exc:
        report.problems.append(f"bundle: {type(exc).__name__}: {exc}")
        return
    if not bundle.catalog.live_keys:
        report.problems.append("settings-catalog.json has no live settings: nothing could be changed at Tier 0")
    _check_catalog_defaults(bundle.catalog, report)
    if not bundle.brand_kit.strip():
        report.problems.append("brand-voice.md is empty: the QA judge would have nothing to check copy against")
    if not bundle.inventory.get("routes"):
        report.problems.append("site-inventory.json lists no routes: the context agent could not find anything")
    if not bundle.memory.examples:
        report.notes.append("episodic-seed.jsonl is empty: intake starts with no few-shot examples")
    else:
        report.notes.append(f"{len(bundle.memory.examples)} few-shot examples")
    if bundle.golden_path is None:
        report.notes.append("no golden-requests.jsonl: this tenant has no eval set yet")


def _check_catalog_defaults(catalog: Catalog, report: PortInReport) -> None:
    for key in catalog.live_keys:
        setting = catalog.settings[key]
        if setting.default != "" and catalog.validate(key, setting.default):
            report.problems.append(f"catalog {key}: its default {setting.default!r} fails its own rules")


def _has_secrets(vault: SecretsVault, tid: str) -> bool:
    try:
        vault.secrets_for(tid)
    except VaultError:
        return False
    return True

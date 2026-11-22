"""Per-site secrets: each tenant's site has its own pipeline secret and its own approval secret.

A leaked pair affects one site; rotating it touches one entry. Nothing here falls back to
another tenant's secrets, and two tenants holding the same secret is refused, so a mix-up can
never let one client's key sign for another client's site (MULTI-SITE.md principle 4).

  EnvVault   LOTUS_<TENANT>_PIPELINE_SECRET / LOTUS_<TENANT>_APPROVAL_SECRET (tenant id upper-cased,
             '-' -> '_'), e.g. LOTUS_PHO_SHO_PIPELINE_SECRET
  FileVault  <root>/<tenant>/wp.json  {"pipeline": "...", "approval": "..."}, readable by its owner only
  MemoryVault  in-process, for tests and the fake-site demo
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from .. import paths
from ..config import APPROVAL_SECRET_ENV, MIN_SECRET_LENGTH, PIPELINE_SECRET_ENV, Secrets


class VaultError(LookupError):
    """No usable secrets for this tenant (missing, short, shared, or readable by others)."""


class SecretsVault(Protocol):
    def secrets_for(self, tenant_id: str) -> Secrets: ...


def check_pair(tenant_id: str, pair: Secrets) -> Secrets:
    if len(pair.pipeline) < MIN_SECRET_LENGTH or len(pair.approval) < MIN_SECRET_LENGTH:
        raise VaultError(f"{tenant_id}: secrets must be at least {MIN_SECRET_LENGTH} characters each")
    if pair.pipeline == pair.approval:
        # Same rule as the plugin: whoever can sign API calls must not also be able to mint approvals.
        raise VaultError(f"{tenant_id}: the pipeline and approval secrets must differ")
    return pair


def check_unshared(vault: SecretsVault, tenant_ids: list[str]) -> None:
    """Refuse a vault in which two tenants hold the same secret (a copy-paste onboarding mistake)."""
    seen: dict[str, str] = {}
    for tid in tenant_ids:
        pair = vault.secrets_for(tid)
        for value in (pair.pipeline, pair.approval):
            if value in seen and seen[value] != tid:
                raise VaultError(f"{seen[value]} and {tid} share a secret; give each site its own pair")
            seen[value] = tid


def env_names(tenant_id: str) -> tuple[str, str]:
    prefix = "LOTUS_" + paths.check_tenant_id(tenant_id).upper().replace("-", "_")
    return f"{prefix}_PIPELINE_SECRET", f"{prefix}_APPROVAL_SECRET"


class EnvVault:
    """Secrets from per-tenant environment variables.

    `unscoped_tenant` lets exactly one tenant use the single-site names (LOTUS_PIPELINE_SECRET,
    LOTUS_APPROVAL_SECRET), so a one-site setup keeps working; every other tenant needs its own.
    """

    def __init__(self, environ: Mapping[str, str] | None = None, *, unscoped_tenant: str | None = None):
        self._environ = os.environ if environ is None else environ
        self._unscoped = unscoped_tenant

    def secrets_for(self, tenant_id: str) -> Secrets:
        pipeline_name, approval_name = env_names(tenant_id)
        pipeline, approval = self._environ.get(pipeline_name, ""), self._environ.get(approval_name, "")
        if not (pipeline or approval) and tenant_id == self._unscoped:
            pipeline_name, approval_name = PIPELINE_SECRET_ENV, APPROVAL_SECRET_ENV
            pipeline, approval = self._environ.get(pipeline_name, ""), self._environ.get(approval_name, "")
        if not (pipeline and approval):
            raise VaultError(f"{tenant_id}: set {pipeline_name} and {approval_name}")
        return check_pair(tenant_id, Secrets(pipeline=pipeline, approval=approval))


class FileVault:
    """Secrets in <root>/<tenant>/wp.json. The file must not be readable by group or others."""

    FILE = "wp.json"

    def __init__(self, root: Path):
        self.root = Path(root)

    def path(self, tenant_id: str) -> Path:
        return self.root / paths.check_tenant_id(tenant_id) / self.FILE

    def secrets_for(self, tenant_id: str) -> Secrets:
        path = self.path(tenant_id)
        try:
            mode = path.stat().st_mode
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise VaultError(f"{tenant_id}: no secrets at {path}") from None
        except (OSError, json.JSONDecodeError) as exc:
            raise VaultError(f"{tenant_id}: cannot read {path}: {exc}") from exc
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise VaultError(f"{tenant_id}: {path} is readable by others; chmod 600 it")
        if not isinstance(raw, dict) or not all(isinstance(raw.get(k), str) for k in ("pipeline", "approval")):
            raise VaultError(f"{tenant_id}: {path} needs string 'pipeline' and 'approval' entries")
        return check_pair(tenant_id, Secrets(pipeline=raw["pipeline"], approval=raw["approval"]))

    def store(self, tenant_id: str, pair: Secrets) -> Path:
        """Write (or rotate) a tenant's pair with owner-only permissions."""
        check_pair(tenant_id, pair)
        path = self.path(tenant_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"pipeline": pair.pipeline, "approval": pair.approval}, handle)
        os.replace(tmp, path)
        return path


class MemoryVault:
    def __init__(self, pairs: Mapping[str, Secrets] | None = None):
        self._pairs = dict(pairs or {})
        for tid, pair in self._pairs.items():
            check_pair(tid, pair)

    def secrets_for(self, tenant_id: str) -> Secrets:
        try:
            return self._pairs[tenant_id]
        except KeyError:
            raise VaultError(f"{tenant_id}: no secrets in the vault") from None

    def put(self, tenant_id: str, pair: Secrets) -> None:
        self._pairs[tenant_id] = check_pair(tenant_id, pair)

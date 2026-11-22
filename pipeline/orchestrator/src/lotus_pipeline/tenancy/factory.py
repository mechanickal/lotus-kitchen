"""pipeline_for(tenant_id): the one place a pipeline is built, always for exactly one tenant.

It loads that tenant's registry entry, its secrets from the vault, its bundle, a WordPress
client for its site and its model choice, and hands the pipeline a store view scoped to it.
Nothing tenant-specific is global: two pipelines built here for two tenants share only code,
the database (each through its own scoped view) and the shared model gate.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..config import Clock, Secrets, SystemClock
from ..llm import AnthropicProvider, OllamaProvider, Provider, ProviderError
from ..pipeline import Pipeline, TransitionEvent
from ..prompts import PromptLibrary
from ..state import Store
from ..trello import Projector
from ..wp_client import WordPressClient
from .bundle import TenantBundle
from .limits import LimitedProvider, ModelGate
from .registry import TenantRecord, TenantRegistry
from .vault import SecretsVault

ProviderFor = Callable[[TenantRecord], Provider]
WordPressFor = Callable[[TenantRecord, Secrets], Any]


def default_provider(record: TenantRecord) -> Provider:
    if record.model.provider == "anthropic":
        return AnthropicProvider(record.model.model)
    if record.model.provider == "ollama":
        return OllamaProvider(record.model.model)
    raise ProviderError(f"{record.tenant_id}: provider {record.model.provider!r} needs a provider_for override")


def default_wordpress(record: TenantRecord, secrets_: Secrets) -> WordPressClient:
    return WordPressClient(record.tenant.site_url, secrets_.pipeline)


@dataclass
class TenantContext:
    """What a job knows about its tenant once the factory has resolved it."""

    record: TenantRecord
    bundle: TenantBundle
    secrets: Secrets


class PipelineFactory:
    def __init__(
        self,
        *,
        registry: TenantRegistry,
        vault: SecretsVault,
        store: Store,
        clock: Clock | None = None,
        provider_for: ProviderFor = default_provider,
        wordpress_for: WordPressFor = default_wordpress,
        gates: dict[str, ModelGate] | None = None,
        projector: Projector | None = None,
        on_event: Callable[[str, TransitionEvent], None] | None = None,
        prompts: PromptLibrary | None = None,
        bundle_loader: Callable[[str], TenantBundle] = TenantBundle.load,
        fast: bool = False,
        sleep: Callable[[float], None] | None = None,
    ):
        if store.tenant_id is not None:
            raise ValueError("the factory needs the unscoped store; it scopes a view per tenant itself")
        self.registry = registry
        self._vault = vault
        self._store = store
        self._clock = clock or SystemClock()
        self._provider_for = provider_for
        self._wordpress_for = wordpress_for
        # One gate per backend: every tenant on the local GPU shares it. Default: one Ollama call at a time.
        self.gates = gates if gates is not None else {"ollama": ModelGate(1)}
        self._projector = projector
        self._on_event = on_event
        self._prompts = prompts or PromptLibrary()
        self._bundle_loader = bundle_loader
        self._bundles: dict[str, TenantBundle] = {}  # few-shot memory grows per tenant while the process runs
        self._lock = threading.Lock()
        self._fast = fast
        self._sleep = sleep

    def context(self, tenant_id: str) -> TenantContext:
        record = self.registry.require_active(tenant_id)
        return TenantContext(record=record, bundle=self.bundle(tenant_id), secrets=self._vault.secrets_for(tenant_id))

    def bundle(self, tenant_id: str) -> TenantBundle:
        with self._lock:
            if tenant_id not in self._bundles:
                bundle = self._bundle_loader(tenant_id)
                if bundle.tenant_id != tenant_id or (bundle.catalog.tenant and bundle.catalog.tenant != tenant_id):
                    raise ValueError(f"bundle for {tenant_id!r} names another tenant")
                self._bundles[tenant_id] = bundle
            return self._bundles[tenant_id]

    def pipeline_for(self, tenant_id: str) -> Pipeline:
        ctx = self.context(tenant_id)
        provider = self._provider_for(ctx.record)
        gate = self.gates.get(ctx.record.model.provider)
        if gate is not None:
            provider = LimitedProvider(provider, gate)
        on_event = None
        if self._on_event is not None:
            hook = self._on_event

            def on_event(event: TransitionEvent, _tid: str = tenant_id) -> None:
                hook(_tid, event)

        extra = {"sleep": self._sleep} if self._sleep is not None else {}
        return Pipeline(
            provider=provider,
            wp=self._wordpress_for(ctx.record, ctx.secrets),
            store=self._store.for_tenant(tenant_id),
            catalog=ctx.bundle.catalog,
            tenant=ctx.record.tenant,
            secrets_=ctx.secrets,
            clock=self._clock,
            prompts=self._prompts,
            inventory=ctx.bundle.inventory,
            memory=ctx.bundle.memory,
            brand_kit=ctx.bundle.brand_kit,
            projector=self._projector,
            on_event=on_event,
            fast=self._fast,
            **extra,
        )

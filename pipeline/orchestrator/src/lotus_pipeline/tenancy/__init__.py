"""Multi-tenant layer: many separate client sites on one shared pipeline (docs/ai-agency/MULTI-SITE.md).

registry   who the tenants are (identity, site, people, model choice); no secrets
vault      each site's own pipeline + approval secret pair
bundle     each tenant's knowledge (catalog, inventory, brand kit, few-shot memory)
factory    pipeline_for(tenant_id): a pipeline wired for exactly one tenant
jobs       per-tenant FIFO queues, round-robin workers, one job at a time per site
limits     shared model gate, per-tenant rate limit, per-site circuit breaker
gateway    authenticated sender -> tenant -> job (the message text never picks the tenant)
portin     the contract a ported-in client must meet, and its checker
"""

from .bundle import TenantBundle
from .factory import PipelineFactory, TenantContext
from .gateway import Accepted, Gateway, GatewayRefused
from .jobs import Job, JobQueue, Outgoing, Worker, run_pool
from .limits import CircuitBreaker, LimitedProvider, ModelGate, RateLimiter
from .portin import PortInReport, check_port_in
from .registry import Sender, TenantRecord, TenantRegistry, TenantUnavailable, UnknownTenant
from .vault import EnvVault, FileVault, MemoryVault, SecretsVault, VaultError

__all__ = [
    "Accepted",
    "CircuitBreaker",
    "EnvVault",
    "FileVault",
    "Gateway",
    "GatewayRefused",
    "Job",
    "JobQueue",
    "LimitedProvider",
    "MemoryVault",
    "ModelGate",
    "Outgoing",
    "PipelineFactory",
    "PortInReport",
    "RateLimiter",
    "SecretsVault",
    "Sender",
    "TenantBundle",
    "TenantContext",
    "TenantRecord",
    "TenantRegistry",
    "TenantUnavailable",
    "UnknownTenant",
    "VaultError",
    "Worker",
    "check_port_in",
    "run_pool",
]

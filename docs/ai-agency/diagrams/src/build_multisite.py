"""Generates lotus-multisite.html (the multi-site design). Run: python3 build_multisite.py

Same look as build_diagram.py. Traces one request from Client A through the shared pipeline to Client A's
site only; isolation walls separate the tenants' data. Dashed boxes are planned (this is a design).
"""
from pathlib import Path

from diagram_kit import Canvas

OUT = Path(__file__).resolve().parent.parent / "lotus-multisite.html"
c = Canvas(1600, 1548)

c.text(64, 70, "lotus pipeline, design for many clients", "kicker")
c.text(64, 112, "Multi-Site Architecture", "h1")
c.text(64, 146, "Many separate clients share one pipeline. Each request runs for exactly one tenant: its own data, secrets,", "lede")
c.text(64, 168, "approver and WordPress site. The tenant comes from who sent the message, never from what it says.", "lede")

c.band(184, 136, "clients", ["each one a separate", "business"])
c.band(360, 136, "control plane", ["who is asking,", "which site"])
c.band(536, 136, "orchestration", ["fair, one change at", "a time per site"])
c.band(712, 136, "shared pipeline", ["same code for", "every client"])
c.band(888, 136, "tenant data", ["per client,", "never mixed"])
c.band(1064, 272, "wordpress sites", ["one install", "per client"])

c.raw('<rect x="1248" y="664" width="288" height="672" rx="18" class="lane"/>')
c.text(1272, 696, "safety gates, per tenant", "clabel")
c.text(1272, 714, "the single-site gates plus a tenant check", "csub")

# clients
c.box(240, 208, 168, 88, "Client A founder", ["Lotus Kitchen"], kind="human", step=1)
c.box(424, 208, 168, 88, "Client B founder", ["another business"], kind="human")
c.box(608, 208, 168, 88, "Client C founder", ["another business"], kind="human")
c.box(1008, 208, 184, 88, "Agency staff", ["see only their assigned clients"], kind="human")
for x in (324, 508, 692):
    c.arrow([(x, 296), (x, 378)])
c.text(332, 342, "message", "alabel-flow")

# control plane
c.box(240, 384, 536, 88, "Gateway", ["authenticated sender to tenant id; unknown senders and paused tenants refused; per-tenant rate limit"], dashed=True, wrap=70, step=2)
c.box(792, 384, 192, 88, "Tenant registry", ["site URL, approver, staff, model, status"], kind="data", dashed=True)
c.box(1008, 384, 184, 88, "Secrets vault", ["own pipeline + approval secret per site"], kind="data", dashed=True, tag_side="left")
c.arrow([(776, 428), (786, 428)])

# orchestration
c.box(240, 560, 344, 88, "Job queue", ["one first-in-first-out queue per tenant, taken round-robin so no client starves"], dashed=True, wrap=48, step=3)
c.box(632, 560, 320, 88, "Workers", ["stateless; build a pipeline for one tenant per job from its registry entry"], dashed=True, wrap=44, step=4)
c.box(992, 560, 200, 88, "State store", ["rows carry tenant_id; Postgres row-level security"], kind="data", dashed=True, tag_side="left")
c.arrow([(412, 472), (412, 554)], "job + tenant id", 420, 516)
c.arrow([(584, 604), (626, 604)])
c.arrow([(952, 604), (986, 604)])
c.arrow([(888, 472), (888, 512), (792, 512), (792, 554)], "tenant config", 896, 504)
c.arrow([(1100, 472), (1100, 528), (830, 528), (830, 554)])

# shared pipeline
c.box(240, 736, 184, 88, "Shared model", ["Ollama on one GPU with a call limit, or Claude per tenant"], kind="ai", wrap=26)
c.box(456, 736, 736, 88, "Pipeline for one tenant", ["intake, context and planner agents; compiler, risk router, QA and publisher. Unchanged from the single-site pipeline, always built for exactly one tenant"], tag="code + AI", wrap=96, step=5)
c.arrow([(792, 648), (792, 730)], "builds", 800, 700)
c.arrow([(456, 780), (430, 780)])

# tenant data
c.box(240, 912, 184, 88, "Shared templates", ["prompts and golden-set tests, no client data"], kind="data")
c.box(456, 912, 208, 88, "Tenant A bundle", ["catalog, inventory, brand kit, past requests"], kind="data")
c.box(696, 912, 208, 88, "Tenant B bundle", ["its own catalog and knowledge"], kind="data")
c.box(936, 912, 208, 88, "Tenant C bundle", ["its own catalog and knowledge"], kind="data")
for x in (680, 920):
    c.raw(f'<line x1="{x}" y1="904" x2="{x}" y2="1316" class="wall"/>')
c.text(800, 1018, "isolated", "walltext", "middle")
c.text(1040, 1018, "isolated", "walltext", "middle")
c.arrow([(560, 824), (560, 906)], "own data only", 568, 870)

# sites
c.box(456, 1128, 208, 112, "Site A", ["WordPress + lotus/v1 plugin, site id A, own secrets"], kind="site", step=11)
c.box(696, 1128, 208, 112, "Site B", ["own plugin, site id B, own secrets"], kind="site")
c.box(936, 1128, 208, 112, "Site C", ["own plugin, site id C, own secrets"], kind="site")

# safety lane
c.box(1280, 728, 224, 84, "Tenant check", ["job, data and token all belong to one tenant"], dashed=True, step=6)
c.box(1280, 844, 224, 84, "Risk router", ["deterministic score; 50+ or Tier 2 to staff"], step=7)
c.box(1280, 960, 224, 84, "QA on the preview", ["checks D1 to D5 + LLM judge"], tag="code + AI", step=8)
c.box(1280, 1076, 224, 84, "Founder approval", ["token names tenant and site (aud)"], kind="person", step=9)
c.box(1280, 1192, 224, 84, "Protected publishing", ["no AI; publisher and plugin both check the site"], step=10)
c.arrow([(1192, 768), (1274, 768)], "changeset", 1233, 760, anchor="middle")
c.arrow([(1392, 812), (1392, 838)], kind="safe")
c.arrow([(1392, 928), (1392, 954)], kind="safe")
c.arrow([(1392, 1044), (1392, 1070)], kind="safe")
c.arrow([(1392, 1160), (1392, 1186)], kind="safe")
c.arrow([(1280, 1234), (1232, 1234), (1232, 1322), (560, 1322), (560, 1246)], kind="safe")
c.text(896, 1312, "signed publish, aud = site A only", "alabel-safe", "middle")
c.arrow([(1504, 886), (1560, 886), (1560, 252), (1198, 252)], "risky: to that client's staff", 1552, 560, kind="risk", anchor="end")

# footer
c.raw('<rect x="64" y="1368" width="1472" height="148" rx="18" class="note" filter="url(#lift)"/>')
c.text(88, 1402, "Isolation:", "ntitle")
c.text(160, 1402, "the tenant comes from the authenticated sender. Per-site secrets and approval tokens bound to one site. Database rows", "nbody")
c.text(88, 1424, "carry the tenant id and row-level security enforces it. Few-shot examples only from the same client. A busy or broken site affects only itself.", "nbody")
c.raw('<line x1="88" y1="1446" x2="1512" y2="1446" class="rule"/>')
x = 88
for kind, label in (("human", "person"), ("ai", "AI agent"), ("code", "deterministic code"), ("data", "data"),
                    ("site", "WordPress"), ("planned", "planned (this design)")):
    cls = "box k-code dashed" if kind == "planned" else f"box k-{kind}"
    c.raw(f'<rect x="{x}" y="1462" width="26" height="18" rx="6" class="{cls}"/>')
    c.text(x + 34, 1476, label, "nbody")
    x += 34 + round(len(label) * 7.3) + 26
for kind, label in (("flow", "request flow"), ("safe", "safety path"), ("risk", "risky: to staff")):
    c.arrow([(x, 1471), (x + 30, 1471)], kind=kind)
    c.text(x + 40, 1476, label, "nbody")
    x += 40 + round(len(label) * 7.3) + 26
c.badge(102, 1500, 1)
c.text(124, 1505, "to 11: one request from Client A, which only ever touches Client A's data and site", "nbody")

OUT.write_text(c.page(
    "Lotus Multi-Site Architecture",
    "Multi-site design: three clients send messages through a gateway that maps each sender to a tenant; a per-tenant "
    "job queue feeds stateless workers that build the shared pipeline for one tenant; each tenant's data and WordPress "
    "site are isolated; safety gates include a tenant check and approvals bound to one site.",
    extra_css=(
        ".wall { stroke: var(--safe); stroke-width: 2; stroke-dasharray: 3 6; opacity: .55; }\n"
        ".walltext { font: 600 11.5px var(--body); fill: var(--safe); letter-spacing: .4px; }\n"
    ),
), encoding="utf-8")
print("ok", OUT.stat().st_size)

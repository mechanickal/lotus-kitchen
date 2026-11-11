"""Generates lotus-architecture.html (the architecture diagram). Run: python3 build_diagram.py

Boxes are coloured by who does the work (people, AI agents, deterministic code, data, WordPress), so the
"agents propose, code checks, people decide" split reads at a glance. Numbered badges trace one request.
The palette and fonts are the Lotus Kitchen theme's (style.css).
"""
import html, textwrap
from pathlib import Path
OUT = Path(__file__).resolve().parent.parent / "lotus-architecture.html"
W, H = 1600, 1572
out = []
def esc(s): return html.escape(s, quote=True)
def text(x, y, s, cls, anchor="start"):
    out.append(f'<text x="{x}" y="{y}" class="{cls}" text-anchor="{anchor}">{esc(s)}</text>')

TAGS = {"human": None, "person": "person", "ai": "AI agent", "code": "code", "data": "data", "site": "WordPress"}

def band(y, h, label, sub):
    out.append(f'<rect x="64" y="{y}" width="1152" height="{h}" rx="18" class="band"/>')
    text(88, y+32, label, "blabel")
    for i, line in enumerate(sub):
        text(88, y+52+i*16, line, "bsub")
def chip(x, y, label, kind, side="right", w=0, h=0):
    cw = round(len(label)*6.5 + 18)
    cx = x + w - 14 - cw if side == "right" else x + 14
    out.append(f'<rect x="{cx}" y="{y-10}" width="{cw}" height="20" rx="10" class="chip chip-{kind}"/>')
    text(cx + cw/2, y+4, label, "chiptext", "middle")
def badge(x, y, n):
    out.append(f'<circle cx="{x}" cy="{y}" r="14" class="badge"/>')
    text(x, y+5, str(n), "badgetext", "middle")
def box(x, y, w, h, title, body, kind="code", dashed=False, wrap=None, step=None, tag=None, tag_side="right"):
    cls = f"box k-{kind}" + (" dashed" if dashed else "")
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" class="{cls}" filter="url(#lift)"/>')
    cx = x + w/2
    wrap = wrap or max(18, int(w/7.1))
    lines = []
    for para in body:
        lines += textwrap.wrap(para, wrap)
    tlines = textwrap.wrap(title, max(14, int(w/9.6)))
    total = len(tlines)*21 + len(lines)*18
    yy = y + h/2 - total/2 + 16
    tc, bc = ("t-human", "b-human") if kind == "human" else ("t-title", "b-body")
    for t in tlines:
        text(cx, yy, t, tc, "middle"); yy += 21
    yy += 1
    for l in lines:
        text(cx, yy, l, bc, "middle"); yy += 18
    label = "planned" if dashed else (tag or TAGS[kind])
    if label:
        chip(x, y, label, "planned" if dashed else kind, tag_side, w, h)
    if step:
        badge(x + 4, y + 4, step)
def arrow(points, label=None, lx=None, ly=None, kind="flow", anchor="start"):
    d = "M" + " L".join(f"{x},{y}" for x, y in points)
    out.append(f'<path d="{d}" class="a-{kind}" marker-end="url(#m-{kind})"/>')
    if label:
        text(lx, ly, label, "alabel-" + kind, anchor)

# title
text(64, 70, "lotus kitchen, ai agency pipeline", "kicker")
text(64, 112, "Lotus Pipeline System Architecture", "h1")
text(64, 146, "AI-assisted WordPress updates for SME founders. Agents propose, deterministic code validates, the founder approves,", "lede")
text(64, 168, "and only a publisher with no AI in it writes to the live site.", "lede")

# bands
band(184, 136, "interface", ["who talks to the system"])
band(360, 136, "orchestration", ["durable lifecycle"])
band(536, 136, "ai agents", ["structured JSON only,", "spotlighted inputs,", "versioned prompts"])
band(712, 136, "core logic", ["deterministic,", "no AI"])
band(888, 136, "data", ["knowledge + evals"])
band(1064, 272, "wordpress", ["client website"])

# safety lane
out.append('<rect x="1248" y="664" width="288" height="672" rx="18" class="lane"/>')
text(1272, 696, "safety gates", "clabel")
text(1272, 714, "in order, before anything goes live", "csub")

# band 1
box(240, 208, 176, 88, "SME founder", ["types a change in plain English"], kind="human", step=1)
box(472, 208, 280, 88, "Founder channel", ["guided demo + CLI today", "chat / WhatsApp gateway planned"])
box(808, 208, 192, 88, "Trello board", ["state shown as cards, signed staff commands"], dashed=True)
box(1040, 208, 152, 88, "Agency staff", ["review risky changes"], kind="human")
arrow([(416, 252), (466, 252)], "request", 441, 240, anchor="middle")
arrow([(1040, 252), (1006, 252)])

# band 2
box(472, 384, 456, 88, "Orchestrator: change-request state machine", ["Python, explicit legal transitions, idempotent intake, rework cap of 2, maps 1:1 onto LangGraph"], wrap=62)
box(984, 384, 208, 100, "State store", ["SQLite checkpoints + append-only audit (Postgres + RLS planned)"], kind="data")
arrow([(928, 428), (978, 428)])
arrow([(560, 296), (560, 378)], "change request", 552, 342, anchor="end")
arrow([(680, 384), (680, 302)], "message + preview link", 690, 342)
arrow([(860, 384), (860, 302)], "card moves", 870, 342)

# band 3
box(240, 560, 216, 88, "Intake agent", ["intent + values, 3-sample vote, asks when unsure"], kind="ai", step=2)
box(504, 560, 216, 88, "Context agent", ["finds where things live, current values, cites evidence"], kind="ai", step=3)
box(768, 560, 216, 88, "Planner agent", ["smallest safe change as typed ops, flags side effects"], kind="ai", step=4)
arrow([(600, 472), (600, 516), (348, 516), (348, 554)], "dispatch", 470, 508, anchor="middle")
arrow([(456, 604), (498, 604)])
arrow([(720, 604), (762, 604)])

# band 4
box(240, 736, 216, 100, "Model provider", ["local Ollama (Qwen3, Gemma 3, Phi-4 mini), Claude API, or offline replay"], wrap=30)
box(504, 736, 216, 88, "Signed WP client", ["HMAC-signed requests, nonce, checks the changeset hash"], tag_side="left")
box(768, 736, 216, 100, "Compiler + validation", ["checks ops against the settings catalog, canonical SHA-256"], step=5)
arrow([(312, 736), (312, 654)], "structured JSON", 320, 700)
arrow([(660, 648), (660, 730)], "live reads", 668, 700)
arrow([(876, 648), (876, 730)], "typed ops", 884, 700)
arrow([(768, 780), (726, 780)], "stage", 747, 772, anchor="middle")

# band 5
box(240, 912, 280, 100, "Business knowledge (RAG)", ["settings catalog, site inventory, brand kit, past requests; BM25 + synonyms (pgvector planned)"], kind="data", wrap=40, tag_side="left")
box(768, 912, 280, 88, "Prompts + golden set", ["6 versioned prompt templates, 18 golden requests, hash-stamped fixtures"], kind="data", wrap=40)
arrow([(480, 912), (480, 690), (560, 690), (560, 654)], "top-k facts", 488, 868)

# band 6
box(240, 1188, 232, 112, "Lotus Kitchen site", ["WordPress 7.1.4 + theme; prices, hours, hero driven by settings"], kind="site", step=10)
box(520, 1188, 536, 112, "lotus/v1 plugin", ["signed API as low-privilege lotus_bot, staged changesets, private preview tokens, hash-bound publish, rollback, settings lock, tamper alerts"], kind="site", wrap=74)
arrow([(612, 824), (612, 1182)], "signed REST", 620, 1060)
arrow([(520, 1244), (478, 1244)], kind="safe")

# safety lane
box(1280, 744, 224, 88, "Risk router", ["deterministic score; 50+ or Tier 2 goes to staff"], step=6)
box(1280, 892, 224, 88, "QA on the preview", ["checks D1 to D5 + LLM judge with a rubric"], tag="code + AI", step=7)
box(1280, 1040, 224, 88, "Founder approval", ["reviews the preview; token bound to the changeset hash"], kind="person", step=8)
box(1280, 1196, 224, 88, "Protected publishing", ["no AI; smoke test, auto rollback, one-click undo"], step=9)
arrow([(984, 780), (1274, 780)], "changeset + score", 1130, 772, anchor="middle")
arrow([(1392, 832), (1392, 886)], "routine change", 1402, 864, kind="safe")
arrow([(1392, 980), (1392, 1034)], "checks pass", 1402, 1012, kind="safe")
arrow([(1392, 1128), (1392, 1190)], "approved", 1402, 1164, kind="safe")
arrow([(1280, 1240), (1062, 1240)], "approved publish", 1172, 1232, kind="safe", anchor="middle")
arrow([(1504, 788), (1560, 788), (1560, 252), (1198, 252)], "risky: agency review", 1552, 500, kind="risk", anchor="end")

# footer: security controls, legend, counts
out.append('<rect x="64" y="1368" width="1472" height="172" rx="18" class="note" filter="url(#lift)"/>')
text(88, 1402, "Security controls:", "ntitle")
text(214, 1402, "HMAC-signed requests with replay guard. Low-privilege bot user. No AI can publish. Single-use approvals bound to the", "nbody")
text(88, 1424, "changeset hash. Settings lock + tamper detection. Untrusted text is spotlighted. Append-only audit trail. Every change can be undone.", "nbody")
out.append('<line x1="88" y1="1446" x2="1512" y2="1446" class="rule"/>')
x = 88
for kind, label in (("human", "person"), ("ai", "AI agent"), ("code", "deterministic code"), ("data", "data"),
                    ("site", "WordPress"), ("planned", "planned or partly built")):
    cls = "box k-code dashed" if kind == "planned" else f"box k-{kind}"
    out.append(f'<rect x="{x}" y="1462" width="26" height="18" rx="6" class="{cls}"/>')
    text(x + 34, 1476, label, "nbody")
    x += 34 + round(len(label) * 7.3) + 26
for kind, label in (("flow", "request flow"), ("safe", "safety path"), ("risk", "risky: to staff")):
    arrow([(x, 1471), (x + 30, 1471)], kind=kind)
    text(x + 40, 1476, label, "nbody")
    x += 40 + round(len(label) * 7.3) + 26
badge(102, 1512, 1)
text(124, 1517, "to 10: one founder request, from message to live site", "nbody")
text(1512, 1517, "67 plugin tests on real WordPress, 278 orchestrator tests, 75/75 end-to-end steps (22 attacks)", "nbody", "end")

svg_body = "\n".join(out)
defs = '''<defs>
<filter id="lift" x="-10%" y="-10%" width="120%" height="140%"><feDropShadow dx="0" dy="2" stdDeviation="3" class="shadow"/></filter>
<marker id="m-flow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="mk-flow"/></marker>
<marker id="m-safe" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="mk-safe"/></marker>
<marker id="m-risk" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="mk-risk"/></marker>
</defs>'''
LIGHT = """
  --page: #f6efe6; --band: #fffaf3; --band-edge: #eadfce; --ink: #2a1f2d; --muted: #6f6275; --line: #9a8c9e;
  --human: #9c2f4d; --human-ink: #ffffff; --human-muted: #f6dbe3;
  --person: #fbe8ed; --person-edge: #e2a9b8; --person-tag: #9c2f4d;
  --ai: #f1eaf8; --ai-edge: #c3acdc; --ai-tag: #6a3f8f;
  --code: #e8f3ef; --code-edge: #9fcab8; --code-tag: #2c6a55;
  --data: #fbf1df; --data-edge: #e3c48f; --data-tag: #8a5a14;
  --site: #e8f0f9; --site-edge: #a9c2e0; --site-tag: #2f5d8c;
  --planned: #fffaf3; --planned-edge: #b9aab0; --planned-tag: #7a6d80;
  --lane: #fcf4f1; --lane-edge: #e2b8c4; --safe: #9c2f4d; --risk: #c2691f;
  --badge: #3b1f4a; --badge-ink: #ffffff; --chip-ink: #ffffff; --shadow: rgba(59, 31, 74, 0.10);"""
DARK = """
  --page: #141016; --band: #1d1820; --band-edge: #322b36; --ink: #f4efe8; --muted: #a79fae; --line: #8d8295;
  --human: #b23a5c; --human-ink: #ffffff; --human-muted: #f6d3dd;
  --person: #2c1c23; --person-edge: #7a3c50; --person-tag: #f09bb3;
  --ai: #241c2e; --ai-edge: #6a4f8a; --ai-tag: #c9a8ec;
  --code: #172420; --code-edge: #3f7a66; --code-tag: #8fd6bb;
  --data: #2a2214; --data-edge: #7a5f2c; --data-tag: #e8c27a;
  --site: #172130; --site-edge: #3f5f86; --site-tag: #9cc2ee;
  --planned: #1d1820; --planned-edge: #5d5263; --planned-tag: #a79fae;
  --lane: #1f161b; --lane-edge: #6b3a4a; --safe: #e58aa3; --risk: #e8a54b;
  --badge: #e8a54b; --badge-ink: #141016; --chip-ink: #141016; --shadow: rgba(0, 0, 0, 0.45); color-scheme: dark;"""
page = f'''<title>Lotus Pipeline Architecture</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Fraunces:ital,wght@0,600;0,700;1,500&family=Inter:wght@400;500;600;700&display=swap">
<style>
/* Layout: one fixed-coordinate SVG of layered bands plus a safety lane, scaled to the page width. */
:root {{{LIGHT}
  --display: Fraunces, Georgia, "Times New Roman", serif; --body: Inter, "Segoe UI", system-ui, sans-serif;
}}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{{DARK} }} }}
:root[data-theme="dark"] {{{DARK} }}
body {{ background: var(--page); color: var(--ink); font-family: var(--body); }}
.wrap {{ padding-block: 24px; padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px)); }}
.scroll {{ overflow-x: auto; }}
svg {{ display: block; width: 100%; min-width: 960px; max-width: 1600px; height: auto; margin: 0 auto; background: var(--page); }}
.kicker {{ font: italic 500 19px var(--display); fill: var(--human); }}
.h1 {{ font: 700 40px var(--display); fill: var(--ink); letter-spacing: -0.6px; }}
.lede {{ font: 400 16.5px var(--body); fill: var(--muted); }}
.band {{ fill: var(--band); stroke: var(--band-edge); }}
.blabel {{ font: italic 500 19px var(--display); fill: var(--ink); }}
.bsub {{ font: 400 12.5px var(--body); fill: var(--muted); }}
.box {{ stroke-width: 1.3; }}
.k-human {{ fill: var(--human); stroke: var(--human); }}
.k-person {{ fill: var(--person); stroke: var(--person-edge); }}
.k-ai {{ fill: var(--ai); stroke: var(--ai-edge); }}
.k-code {{ fill: var(--code); stroke: var(--code-edge); }}
.k-data {{ fill: var(--data); stroke: var(--data-edge); }}
.k-site {{ fill: var(--site); stroke: var(--site-edge); }}
.dashed {{ fill: var(--planned); stroke: var(--planned-edge); stroke-dasharray: 6 4; }}
.shadow {{ flood-color: var(--shadow); }}
.lane {{ fill: var(--lane); stroke: var(--lane-edge); stroke-dasharray: 6 4; }}
.clabel {{ font: italic 600 19px var(--display); fill: var(--safe); }}
.csub {{ font: 400 12.5px var(--body); fill: var(--muted); }}
.t-title {{ font: 600 16px var(--display); fill: var(--ink); }}
.b-body {{ font: 400 12.8px var(--body); fill: var(--muted); }}
.t-human {{ font: 600 16px var(--display); fill: var(--human-ink); }}
.b-human {{ font: 400 12.8px var(--body); fill: var(--human-muted); }}
.chip {{ stroke: var(--page); stroke-width: 2; }}
.chip-person {{ fill: var(--person-tag); }} .chip-ai {{ fill: var(--ai-tag); }} .chip-code {{ fill: var(--code-tag); }}
.chip-data {{ fill: var(--data-tag); }} .chip-site {{ fill: var(--site-tag); }} .chip-planned {{ fill: var(--planned-tag); }}
.chiptext {{ font: 600 11px var(--body); fill: var(--chip-ink); letter-spacing: 0.3px; }}
.badge {{ fill: var(--badge); stroke: var(--page); stroke-width: 3; }}
.badgetext {{ font: 700 13.5px var(--body); fill: var(--badge-ink); }}
.a-flow {{ fill: none; stroke: var(--line); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }}
.a-safe {{ fill: none; stroke: var(--safe); stroke-width: 2.2; stroke-linecap: round; stroke-linejoin: round; }}
.a-risk {{ fill: none; stroke: var(--risk); stroke-width: 2; stroke-dasharray: 7 5; stroke-linecap: round; stroke-linejoin: round; }}
.mk-flow {{ fill: var(--line); }} .mk-safe {{ fill: var(--safe); }} .mk-risk {{ fill: var(--risk); }}
.alabel-flow {{ font: 400 12.5px var(--body); fill: var(--muted); }}
.alabel-safe {{ font: 600 12.5px var(--body); fill: var(--safe); }}
.alabel-risk {{ font: 600 12.5px var(--body); fill: var(--risk); }}
.note {{ fill: var(--band); stroke: var(--band-edge); }}
.rule {{ stroke: var(--band-edge); }}
.ntitle {{ font: 600 13.5px var(--body); fill: var(--ink); }}
.nbody {{ font: 400 13.5px var(--body); fill: var(--muted); }}
</style>
<div class="wrap"><div class="scroll">
<svg viewBox="0 0 {W} {H}" role="img" aria-label="Lotus Pipeline system architecture: founder request flows through the orchestrator, AI agents and deterministic core, then risk routing, QA, founder approval and protected publishing to WordPress.">
{defs}
{svg_body}
</svg>
</div></div>
'''
assert "—" not in page and "–" not in page, "em/en dash found"
OUT.write_text(page, encoding="utf-8")
print("ok", len(page))

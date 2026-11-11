"""Generates lotus-architecture.html (the architecture diagram). Run: python3 build_diagram.py"""
import html, textwrap
from pathlib import Path
OUT = Path(__file__).resolve().parent.parent / "lotus-architecture.html"
W, H = 1600, 1540
out = []
def esc(s): return html.escape(s, quote=True)
def text(x, y, s, cls, anchor="start"):
    out.append(f'<text x="{x}" y="{y}" class="{cls}" text-anchor="{anchor}">{esc(s)}</text>')
def band(y, h, label, sub):
    out.append(f'<rect x="64" y="{y}" width="1152" height="{h}" rx="14" class="band"/>')
    text(88, y+28, label, "blabel")
    for i, line in enumerate(sub):
        text(88, y+46+i*16, line, "bsub")
def box(x, y, w, h, title, body, kind="box", dashed=False, wrap=None):
    cls = kind + (" dashed" if dashed else "")
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" class="{cls}"/>')
    cx = x + w/2
    wrap = wrap or max(18, int(w/7.1))
    lines = []
    for para in body:
        lines += textwrap.wrap(para, wrap)
    tlines = textwrap.wrap(title, max(14, int(w/9.2)))
    total = len(tlines)*20 + len(lines)*18
    yy = y + h/2 - total/2 + 15
    tc = "t-dark" if kind == "dark" else "t-title"
    bc = "b-dark" if kind == "dark" else "b-body"
    for t in tlines:
        text(cx, yy, t, tc, "middle"); yy += 20
    yy += 2
    for l in lines:
        text(cx, yy, l, bc, "middle"); yy += 18
def arrow(points, label=None, lx=None, ly=None, kind="flow", anchor="start"):
    d = "M" + " L".join(f"{x},{y}" for x, y in points)
    out.append(f'<path d="{d}" class="a-{kind}" marker-end="url(#m-{kind})"/>')
    if label:
        text(lx, ly, label, "alabel-" + kind, anchor)

# title
text(64, 92, "Lotus Pipeline System Architecture", "h1")
text(64, 128, "AI-assisted WordPress updates for SME founders. Agents propose, deterministic code validates, the founder approves,", "lede")
text(64, 150, "and only a publisher with no AI in it writes to the live site.", "lede")

# bands
band(184, 136, "INTERFACE", ["who talks to the system"])
band(360, 136, "ORCHESTRATION", ["durable lifecycle"])
band(536, 136, "AI AGENTS", ["structured JSON only,", "spotlighted inputs,", "versioned prompts"])
band(712, 136, "CORE LOGIC", ["deterministic,", "no AI"])
band(888, 136, "DATA", ["knowledge + evals"])
band(1064, 272, "WORDPRESS", ["client website"])

# column
out.append('<rect x="1248" y="664" width="288" height="672" rx="14" class="col"/>')
text(1272, 694, "CONTROL & SECURITY", "clabel")

# band 1
box(240, 208, 176, 88, "SME founder", ["types a change in plain English"], kind="dark")
box(472, 208, 280, 88, "Founder channel", ["guided demo + CLI today", "chat / WhatsApp gateway planned"])
box(808, 208, 192, 88, "Trello board", ["state shown as cards, signed staff commands"], dashed=True)
box(1040, 208, 152, 88, "Agency staff", ["review risky changes"], kind="dark")
arrow([(416, 252), (466, 252)], "request", 441, 240, anchor="middle")
arrow([(1040, 252), (1006, 252)])

# band 2
box(472, 384, 456, 88, "Orchestrator: change-request state machine", ["Python, explicit legal transitions, idempotent intake, rework cap of 2, maps 1:1 onto LangGraph"], wrap=62)
box(984, 384, 208, 88, "State store", ["SQLite checkpoints + append-only audit (Postgres + RLS planned)"])
arrow([(928, 428), (978, 428)])
arrow([(560, 296), (560, 378)], "change request", 552, 342, anchor="end")
arrow([(680, 384), (680, 302)], "message + preview link", 690, 342)
arrow([(860, 384), (860, 302)], "card moves", 870, 342)

# band 3
box(240, 560, 216, 88, "Intake agent", ["intent + values, 3-sample vote, asks when unsure"])
box(504, 560, 216, 88, "Context agent", ["finds where things live, current values, cites evidence"])
box(768, 560, 216, 88, "Planner agent", ["smallest safe change as typed ops, flags side effects"])
arrow([(600, 472), (600, 516), (348, 516), (348, 554)], "dispatch", 470, 508, anchor="middle")
arrow([(456, 604), (498, 604)])
arrow([(720, 604), (762, 604)])

# band 4
box(240, 736, 216, 88, "Model provider", ["local Ollama (Qwen3, Gemma 3, Phi-4 mini), Claude API, or offline replay"], wrap=30)
box(504, 736, 216, 88, "Signed WP client", ["HMAC-signed requests, nonce, checks the changeset hash"])
box(768, 736, 216, 88, "Compiler + validation", ["checks ops against the settings catalog, canonical SHA-256"])
arrow([(312, 736), (312, 654)], "structured JSON", 320, 700)
arrow([(660, 648), (660, 730)], "live reads", 668, 700)
arrow([(876, 648), (876, 730)], "typed ops", 884, 700)
arrow([(768, 780), (726, 780)], "stage", 747, 772, anchor="middle")

# band 5
box(240, 912, 280, 88, "Business knowledge (RAG)", ["settings catalog, site inventory, brand kit, past requests; BM25 + synonyms (pgvector planned)"], wrap=40)
box(768, 912, 280, 88, "Prompts + golden set", ["6 versioned prompt templates, 18 golden requests, hash-stamped fixtures"], wrap=40)
arrow([(480, 912), (480, 690), (560, 690), (560, 654)], "top-k facts", 488, 868)

# band 6
box(240, 1188, 232, 112, "Lotus Kitchen site", ["WordPress 7.1.4 + theme; prices, hours, hero driven by settings"])
box(520, 1188, 536, 112, "lotus/v1 plugin", ["signed API as low-privilege lotus_bot, staged changesets, private preview tokens, hash-bound publish, rollback, settings lock, tamper alerts"], wrap=74)
arrow([(612, 824), (612, 1182)], "signed REST", 620, 1060)
arrow([(520, 1244), (478, 1244)])

# control column
box(1280, 728, 224, 88, "Risk router", ["deterministic score; 50+ or Tier 2 goes to staff"], kind="ctl")
box(1280, 884, 224, 88, "QA on the preview", ["checks D1 to D5 + LLM judge with a rubric"], kind="ctl")
box(1280, 1040, 224, 88, "Founder approval", ["reviews the preview; token bound to the changeset hash"], kind="ctl")
box(1280, 1196, 224, 88, "Protected publishing", ["no AI; smoke test, auto rollback, one-click undo"], kind="ctl")
arrow([(984, 780), (1274, 780)], "changeset + score", 1130, 772, anchor="middle")
arrow([(1392, 816), (1392, 878)], "routine change", 1402, 852, kind="ctl")
arrow([(1392, 972), (1392, 1034)], "checks pass", 1402, 1008, kind="ctl")
arrow([(1392, 1128), (1392, 1190)], "approved", 1402, 1164, kind="ctl")
arrow([(1280, 1240), (1062, 1240)], "approved publish", 1172, 1232, kind="ctl", anchor="middle")
arrow([(1504, 772), (1560, 772), (1560, 252), (1198, 252)], "risky: agency review", 1552, 500, kind="ctl", anchor="end")

# legend + controls
out.append('<rect x="64" y="1368" width="1472" height="112" rx="12" class="note"/>')
text(88, 1400, "Security controls:", "ntitle")
text(212, 1400, "HMAC-signed requests with replay guard. Low-privilege bot user. No AI can publish. Single-use approvals bound to the", "nbody")
text(88, 1422, "changeset hash. Settings lock + tamper detection. Untrusted text is spotlighted. Append-only audit trail. Every change can be undone.", "nbody")
out.append('<rect x="88" y="1442" width="28" height="18" rx="4" class="box"/>')
text(124, 1456, "built and tested", "nbody")
out.append('<rect x="252" y="1442" width="28" height="18" rx="4" class="box dashed"/>')
text(288, 1456, "planned or partly built", "nbody")
text(1512, 1456, "67 plugin tests on real WordPress, 278 orchestrator tests, 75/75 end-to-end steps (22 attacks)", "nbody", "end")

svg_body = "\n".join(out)
defs = '''<defs>
<marker id="m-flow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="mk-flow"/></marker>
<marker id="m-ctl" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="mk-ctl"/></marker>
</defs>'''
page = f'''<title>Lotus Pipeline Architecture</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@600;700;800&family=IBM+Plex+Sans:wght@400;500;600&display=swap">
<style>
/* Layout: one fixed-coordinate SVG of layered bands plus a control column, scaled to the page width. */
:root {{
  --page: #f6f7fa; --band: #edf1f8; --band-edge: #e1e7f1; --box: #ffffff; --box-edge: #8fa3c4;
  --ink: #141b2b; --muted: #4f5b70; --dark: #1b2436; --dark-ink: #ffffff; --dark-muted: #c9d2e3;
  --line: #5b6b86; --ctl: #b8461b; --ctl-fill: #fdf3ec; --ctl-edge: #e3b293; --ctl-box: #ffffff;
  --display: "Plus Jakarta Sans", "Segoe UI", system-ui, sans-serif; --body: "IBM Plex Sans", "Segoe UI", system-ui, sans-serif;
}}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{
  --page: #0f131b; --band: #161c28; --band-edge: #222b3b; --box: #1c2433; --box-edge: #4c6189;
  --ink: #e8edf6; --muted: #a3afc4; --dark: #2c3a57; --dark-ink: #ffffff; --dark-muted: #cfd8ea;
  --line: #8b9ab5; --ctl: #f08a5d; --ctl-fill: #24180f; --ctl-edge: #7a4a2e; --ctl-box: #1f1a17; color-scheme: dark; }} }}
:root[data-theme="dark"] {{
  --page: #0f131b; --band: #161c28; --band-edge: #222b3b; --box: #1c2433; --box-edge: #4c6189;
  --ink: #e8edf6; --muted: #a3afc4; --dark: #2c3a57; --dark-ink: #ffffff; --dark-muted: #cfd8ea;
  --line: #8b9ab5; --ctl: #f08a5d; --ctl-fill: #24180f; --ctl-edge: #7a4a2e; --ctl-box: #1f1a17; color-scheme: dark; }}
body {{ background: var(--page); color: var(--ink); font-family: var(--body); }}
.wrap {{ padding-block: 24px; padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px)); }}
.scroll {{ overflow-x: auto; }}
svg {{ display: block; width: 100%; min-width: 960px; max-width: 1600px; height: auto; margin: 0 auto; }}
.h1 {{ font: 800 40px var(--display); fill: var(--ink); letter-spacing: -0.5px; }}
.lede {{ font: 400 17px var(--body); fill: var(--muted); }}
.band {{ fill: var(--band); stroke: var(--band-edge); }}
.blabel {{ font: 700 12.5px var(--body); fill: var(--ink); letter-spacing: 1.4px; }}
.bsub {{ font: 400 12.5px var(--body); fill: var(--muted); }}
.box {{ fill: var(--box); stroke: var(--box-edge); stroke-width: 1.2; }}
.dashed {{ stroke-dasharray: 5 4; }}
.dark {{ fill: var(--dark); stroke: var(--dark); }}
.ctl {{ fill: var(--ctl-box); stroke: var(--ctl-edge); stroke-width: 1.2; }}
.col {{ fill: var(--ctl-fill); stroke: var(--ctl-edge); stroke-dasharray: 5 4; }}
.clabel {{ font: 700 12.5px var(--body); fill: var(--ctl); letter-spacing: 1.4px; }}
.t-title {{ font: 700 15.5px var(--display); fill: var(--ink); }}
.b-body {{ font: 400 12.8px var(--body); fill: var(--muted); }}
.t-dark {{ font: 700 15.5px var(--display); fill: var(--dark-ink); }}
.b-dark {{ font: 400 12.8px var(--body); fill: var(--dark-muted); }}
.a-flow {{ fill: none; stroke: var(--line); stroke-width: 1.5; }}
.a-ctl {{ fill: none; stroke: var(--ctl); stroke-width: 1.6; }}
.mk-flow {{ fill: var(--line); }} .mk-ctl {{ fill: var(--ctl); }}
.alabel-flow {{ font: 400 12.5px var(--body); fill: var(--muted); }}
.alabel-ctl {{ font: 500 12.5px var(--body); fill: var(--ctl); }}
.note {{ fill: var(--box); stroke: var(--band-edge); }}
.ntitle {{ font: 700 13.5px var(--body); fill: var(--ink); }}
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

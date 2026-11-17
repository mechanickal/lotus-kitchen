"""Generates lotus-architecture.html (the architecture diagram). Run: python3 build_diagram.py

Boxes are coloured by who does the work (people, AI agents, deterministic code, data, WordPress), so the
"agents propose, code checks, people decide" split reads at a glance. Numbered badges trace one request.
The palette and fonts are the Lotus Kitchen theme's (style.css).
"""
from pathlib import Path

from diagram_kit import Canvas

OUT = Path(__file__).resolve().parent.parent / "lotus-architecture.html"
c = Canvas(1600, 1572)

# title
c.text(64, 70, "lotus kitchen, ai agency pipeline", "kicker")
c.text(64, 112, "Lotus Pipeline System Architecture", "h1")
c.text(64, 146, "AI-assisted WordPress updates for SME founders. Agents propose, deterministic code validates, the founder approves,", "lede")
c.text(64, 168, "and only a publisher with no AI in it writes to the live site.", "lede")

# bands
c.band(184, 136, "interface", ["who talks to the system"])
c.band(360, 136, "orchestration", ["durable lifecycle"])
c.band(536, 136, "ai agents", ["structured JSON only,", "spotlighted inputs,", "versioned prompts"])
c.band(712, 136, "core logic", ["deterministic,", "no AI"])
c.band(888, 136, "data", ["knowledge + evals"])
c.band(1064, 272, "wordpress", ["client website"])

# safety lane
c.raw('<rect x="1248" y="664" width="288" height="672" rx="18" class="lane"/>')
c.text(1272, 696, "safety gates", "clabel")
c.text(1272, 714, "in order, before anything goes live", "csub")

# band 1
c.box(240, 208, 176, 88, "SME founder", ["types a change in plain English"], kind="human", step=1)
c.box(472, 208, 280, 88, "Founder channel", ["guided demo + CLI today", "chat / WhatsApp gateway planned"])
c.box(808, 208, 192, 88, "Trello board", ["state shown as cards, signed staff commands"], dashed=True)
c.box(1040, 208, 152, 88, "Agency staff", ["review risky changes"], kind="human")
c.arrow([(416, 252), (466, 252)], "request", 441, 240, anchor="middle")
c.arrow([(1040, 252), (1006, 252)])

# band 2
c.box(472, 384, 456, 88, "Orchestrator: change-request state machine", ["Python, explicit legal transitions, idempotent intake, rework cap of 2, maps 1:1 onto LangGraph"], wrap=62)
c.box(984, 384, 208, 100, "State store", ["SQLite checkpoints + append-only audit (Postgres + RLS planned)"], kind="data")
c.arrow([(928, 428), (978, 428)])
c.arrow([(560, 296), (560, 378)], "change request", 552, 342, anchor="end")
c.arrow([(680, 384), (680, 302)], "message + preview link", 690, 342)
c.arrow([(860, 384), (860, 302)], "card moves", 870, 342)

# band 3
c.box(240, 560, 216, 88, "Intake agent", ["intent + values, 3-sample vote, asks when unsure"], kind="ai", step=2)
c.box(504, 560, 216, 88, "Context agent", ["finds where things live, current values, cites evidence"], kind="ai", step=3)
c.box(768, 560, 216, 88, "Planner agent", ["smallest safe change as typed ops, flags side effects"], kind="ai", step=4)
c.arrow([(600, 472), (600, 516), (348, 516), (348, 554)], "dispatch", 470, 508, anchor="middle")
c.arrow([(456, 604), (498, 604)])
c.arrow([(720, 604), (762, 604)])

# band 4
c.box(240, 736, 216, 100, "Model provider", ["local Ollama (Qwen3, Gemma 3, Phi-4 mini), Claude API, or offline replay"], wrap=30)
c.box(504, 736, 216, 88, "Signed WP client", ["HMAC-signed requests, nonce, checks the changeset hash"], tag_side="left")
c.box(768, 736, 216, 100, "Compiler + validation", ["checks ops against the settings catalog, canonical SHA-256"], step=5)
c.arrow([(312, 736), (312, 654)], "structured JSON", 320, 700)
c.arrow([(660, 648), (660, 730)], "live reads", 668, 700)
c.arrow([(876, 648), (876, 730)], "typed ops", 884, 700)
c.arrow([(768, 780), (726, 780)], "stage", 747, 772, anchor="middle")

# band 5
c.box(240, 912, 280, 100, "Business knowledge (RAG)", ["settings catalog, site inventory, brand kit, past requests; BM25 + synonyms (pgvector planned)"], kind="data", wrap=40, tag_side="left")
c.box(768, 912, 280, 88, "Prompts + golden set", ["6 versioned prompt templates, 18 golden requests, hash-stamped fixtures"], kind="data", wrap=40)
c.arrow([(480, 912), (480, 690), (560, 690), (560, 654)], "top-k facts", 488, 868)

# band 6
c.box(240, 1188, 232, 112, "Lotus Kitchen site", ["WordPress 7.1.4 + theme; prices, hours, hero driven by settings"], kind="site", step=10)
c.box(520, 1188, 536, 112, "lotus/v1 plugin", ["signed API as low-privilege lotus_bot, staged changesets, private preview tokens, hash-bound publish, rollback, settings lock, tamper alerts"], kind="site", wrap=74)
c.arrow([(612, 824), (612, 1182)], "signed REST", 620, 1060)
c.arrow([(520, 1244), (478, 1244)], kind="safe")

# safety lane
c.box(1280, 744, 224, 88, "Risk router", ["deterministic score; 50+ or Tier 2 goes to staff"], step=6)
c.box(1280, 892, 224, 88, "QA on the preview", ["checks D1 to D5 + LLM judge with a rubric"], tag="code + AI", step=7)
c.box(1280, 1040, 224, 88, "Founder approval", ["reviews the preview; token bound to the changeset hash"], kind="person", step=8)
c.box(1280, 1196, 224, 88, "Protected publishing", ["no AI; smoke test, auto rollback, one-click undo"], step=9)
c.arrow([(984, 780), (1274, 780)], "changeset + score", 1130, 772, anchor="middle")
c.arrow([(1392, 832), (1392, 886)], "routine change", 1402, 864, kind="safe")
c.arrow([(1392, 980), (1392, 1034)], "checks pass", 1402, 1012, kind="safe")
c.arrow([(1392, 1128), (1392, 1190)], "approved", 1402, 1164, kind="safe")
c.arrow([(1280, 1240), (1062, 1240)], "approved publish", 1172, 1232, kind="safe", anchor="middle")
c.arrow([(1504, 788), (1560, 788), (1560, 252), (1198, 252)], "risky: agency review", 1552, 500, kind="risk", anchor="end")

# footer: security controls, legend, counts
c.raw('<rect x="64" y="1368" width="1472" height="172" rx="18" class="note" filter="url(#lift)"/>')
c.text(88, 1402, "Security controls:", "ntitle")
c.text(214, 1402, "HMAC-signed requests with replay guard. Low-privilege bot user. No AI can publish. Single-use approvals bound to the", "nbody")
c.text(88, 1424, "changeset hash. Settings lock + tamper detection. Untrusted text is spotlighted. Append-only audit trail. Every change can be undone.", "nbody")
c.raw('<line x1="88" y1="1446" x2="1512" y2="1446" class="rule"/>')
x = 88
for kind, label in (("human", "person"), ("ai", "AI agent"), ("code", "deterministic code"), ("data", "data"),
                    ("site", "WordPress"), ("planned", "planned or partly built")):
    cls = "box k-code dashed" if kind == "planned" else f"box k-{kind}"
    c.raw(f'<rect x="{x}" y="1462" width="26" height="18" rx="6" class="{cls}"/>')
    c.text(x + 34, 1476, label, "nbody")
    x += 34 + round(len(label) * 7.3) + 26
for kind, label in (("flow", "request flow"), ("safe", "safety path"), ("risk", "risky: to staff")):
    c.arrow([(x, 1471), (x + 30, 1471)], kind=kind)
    c.text(x + 40, 1476, label, "nbody")
    x += 40 + round(len(label) * 7.3) + 26
c.badge(102, 1512, 1)
c.text(124, 1517, "to 10: one founder request, from message to live site", "nbody")
c.text(1512, 1517, "67 plugin tests on real WordPress, 278 orchestrator tests, 75/75 end-to-end steps (22 attacks)", "nbody", "end")


OUT.write_text(c.page(
    "Lotus Pipeline Architecture",
    "Lotus Pipeline system architecture: founder request flows through the orchestrator, AI agents and deterministic core, then risk routing, QA, founder approval and protected publishing to WordPress.",
), encoding="utf-8")
print("ok", OUT.stat().st_size)

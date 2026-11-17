"""Shared look for the Lotus diagrams: theme palette (light + dark), fonts, and box/arrow/band helpers.

Each build_*.py script creates a Canvas, draws with its helpers and calls page(); the output is a
theme-aware HTML page holding one SVG. Coloured by who does the work: people, AI agents, code, data, WordPress.
"""
import html, textwrap

TAGS = {"human": None, "person": "person", "ai": "AI agent", "code": "code", "data": "data", "site": "WordPress"}


class Canvas:
    def __init__(self, width, height):
        self.W, self.H, self.out = width, height, []

    def text(self, x, y, s, cls, anchor="start"):
        self.out.append(f'<text x="{x}" y="{y}" class="{cls}" text-anchor="{anchor}">{html.escape(s, quote=True)}</text>')

    def raw(self, svg):
        self.out.append(svg)

    def band(self, y, h, label, sub, x=64, w=1152):
        self.out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" class="band"/>')
        self.text(x + 24, y+32, label, "blabel")
        for i, line in enumerate(sub):
            self.text(x + 24, y+52+i*16, line, "bsub")

    def chip(self, x, y, label, kind, side="right", w=0, h=0):
        cw = round(len(label)*6.5 + 18)
        cx = x + w - 14 - cw if side == "right" else x + 14
        self.out.append(f'<rect x="{cx}" y="{y-10}" width="{cw}" height="20" rx="10" class="chip chip-{kind}"/>')
        self.text(cx + cw/2, y+4, label, "chiptext", "middle")

    def badge(self, x, y, n):
        self.out.append(f'<circle cx="{x}" cy="{y}" r="14" class="badge"/>')
        self.text(x, y+5, str(n), "badgetext", "middle")

    def box(self, x, y, w, h, title, body, kind="code", dashed=False, wrap=None, step=None, tag=None, tag_side="right"):
        cls = f"box k-{kind}" + (" dashed" if dashed else "")
        self.out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" class="{cls}" filter="url(#lift)"/>')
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
            self.text(cx, yy, t, tc, "middle"); yy += 21
        yy += 1
        for l in lines:
            self.text(cx, yy, l, bc, "middle"); yy += 18
        label = "planned" if dashed else (tag or TAGS[kind])
        if label:
            self.chip(x, y, label, "planned" if dashed else kind, tag_side, w, h)
        if step:
            self.badge(x + 4, y + 4, step)

    def arrow(self, points, label=None, lx=None, ly=None, kind="flow", anchor="start"):
        d = "M" + " L".join(f"{x},{y}" for x, y in points)
        self.out.append(f'<path d="{d}" class="a-{kind}" marker-end="url(#m-{kind})"/>')
        if label:
            self.text(lx, ly, label, "alabel-" + kind, anchor)

    def page(self, title, aria, extra_css=""):
        """The finished HTML page (one SVG), with no em or en dashes anywhere."""
        W, H, svg_body = self.W, self.H, "\n".join(self.out)
        defs = DEFS
        page = f'''<title>{title}</title>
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
{extra_css}</style>
<div class="wrap"><div class="scroll">
<svg viewBox="0 0 {W} {H}" role="img" aria-label="{html.escape(aria, quote=True)}">
{defs}
{svg_body}
</svg>
</div></div>
'''
        assert "\u2014" not in page and "\u2013" not in page, "em/en dash found"
        return page


DEFS = '''<defs>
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

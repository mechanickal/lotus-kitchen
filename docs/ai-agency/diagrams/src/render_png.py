"""Renders lotus-architecture.html to lotus-architecture.png (2x), like render_png.js, for machines without Node.

Run: python3 render_png.py   (needs `pip install playwright` and `python -m playwright install chromium`)
"""

from pathlib import Path

from playwright.sync_api import sync_playwright

DIR = Path(__file__).resolve().parent.parent
HEAD = (
    '<!doctype html><html><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1"><style>body{margin:0}</style></head><body>'
)

doc = HEAD + (DIR / "lotus-architecture.html").read_text(encoding="utf-8") + "</body></html>"
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 1632, "height": 900}, device_scale_factor=2, color_scheme="light")
    page.set_content(doc, wait_until="networkidle")
    page.evaluate("document.fonts.ready")
    page.query_selector("svg").screenshot(path=str(DIR / "lotus-architecture.png"))
    browser.close()

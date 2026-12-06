"""Build the static, browser-only reviewer sample from the Flask app assets."""
import json
from pathlib import Path
import shutil

from app import SAMPLES, app
from ledger import ORDERS, lookup_po


root = Path(__file__).resolve().parent
output = root / "docs" / "prototype"
with app.test_request_context():
    html = app.jinja_env.get_template("index.html").render(live=False)
html = html.replace('/static/', './')
html = html.replace('<script src="./app.js"', '<script src="./sample-backend.js" defer></script>\n  <script src="./app.js"')
html = html.replace('<a class="brand" href="/"', '<a class="brand" href="../"')
html = html.replace("Preloaded transcripts exercise the same ledger checks.",
                    "This browser-only sample uses preloaded transcripts and synthetic orders.")
html = html.replace('<span class="mode">Sample workspace</span>', '<span class="mode">Browser sample</span>')
html = html.replace('<p class="eyebrow">WAREHOUSE OPERATIONS</p>',
                    '<p class="eyebrow"><a href="../">View the live Gemini walkthrough</a></p>')
(output / "index.html").write_text("\n".join(line.rstrip() for line in html.splitlines()) + "\n", encoding="utf-8")
(output / "sample-data.json").write_text(json.dumps({
    "orders": [lookup_po(invoice)[0] for invoice in ORDERS], "catalog": ORDERS, "samples": SAMPLES,
}, indent=2), encoding="utf-8")
for filename in ("app.js", "style.css"):
    shutil.copyfile(root / "static" / filename, output / filename)

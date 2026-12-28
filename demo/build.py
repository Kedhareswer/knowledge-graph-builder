"""Makes the view-only website in demo/dist. Needs only Python itself.

Run:  python demo/build.py
The "Get the app" button links to REPO_URL. Set it to an empty value to hide the button.
"""
import json
import os
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC, OUT = HERE.parent / "builder" / "static", HERE / "dist"
REPO = os.getenv("REPO_URL", "https://github.com/Kedhareswer/knowledge-graph-builder")

shutil.rmtree(OUT, ignore_errors=True)
shutil.copytree(STATIC, OUT, ignore=shutil.ignore_patterns("index.html"))
for name in ("demo.css", "icon.svg"):
    shutil.copy(HERE / name, OUT / name)

graph = json.dumps(json.loads((HERE / "bakery.json").read_text(encoding="utf-8")), ensure_ascii=False, separators=(",", ":"))
(OUT / "bakery.js").write_text("window.KB_DEMO=" + graph + "\n", encoding="utf-8")
get = f'<div class="get"><span class="small">The full app runs on your own computer.</span>' + (f'<a class="btn cta" href="{REPO}">Get the app</a>' if REPO else "") + "</div>"
(OUT / "index.html").write_text((HERE / "index.html").read_text(encoding="utf-8").replace("<!--GET-->", get), encoding="utf-8")
(OUT / "_headers").write_text("""/*
  Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
""", encoding="utf-8")
print("Ready:", OUT)

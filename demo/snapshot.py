"""Saves one finished project as demo/bakery.json. Only needed when the demo's graph changes.

Run:  KB_DATA=<folder with the project> uv run python demo/snapshot.py <project id>
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from builder import app  # noqa: E402

pid, out = sys.argv[1], Path(__file__).with_name("bakery.json")
p, page = app.load(pid), app.view(app.load(pid))
page.update(id="demo", neo="", lookalikes=[], findings=[], findings_total=0, ideas=[], review=[], usage={})
if not page["positions"] and out.exists():  # keep the places the dots already had
    page["positions"] = json.loads(out.read_text(encoding="utf-8"))["positions"]
page["originals"] = [{"name": s["name"], "kind": s["kind"], "text": s.get("text", ""), "columns": s.get("columns", []),
                      "rows": s.get("rows", [])} for s in p["sources"]]
out.write_text(json.dumps(page, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(len(page["nodes"]), "things,", len(page["edges"]), "connections,", len(page["answers"]), "answers")

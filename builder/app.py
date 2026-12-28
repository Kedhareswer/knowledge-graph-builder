"""The Knowledge Builder web app.  Run:  uv run python -m builder"""

import json
from collections import Counter
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import engine, llm, neo
from . import graph as G
from .llm import LLMError, Usage
from .sources import read_file, read_paste

HERE = Path(__file__).parent
STORE = Path(os.getenv("KB_DATA", HERE / "projects"))
STORE.mkdir(exist_ok=True)
MAX_BYTES = 50_000_000
MAP = 300  # a bigger graph opens as an overview, and the user walks into it
OPEN = 120  # how many things a place in it shows before its big branches stay closed
app = FastAPI()
jobs, locks, neo_state = {}, {}, {}


@app.middleware("http")
async def only_this_computer(request: Request, call_next):
    """Other websites open in the same browser must not be able to call this app."""
    ok = {"127.0.0.1", "localhost"}
    origin = request.headers.get("origin")
    if urlsplit("//" + request.headers.get("host", "")).hostname not in ok or (origin and urlsplit(origin).hostname not in ok):
        return JSONResponse({"detail": "Open this app at http://127.0.0.1:8100"}, 403)
    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "Requests must come from the app itself"}, 403)
    return await call_next(request)


# ---------- storage: a small JSON file per project, and a second one for its bulky data ----------
BULK = ("sources", "readings", "base", "mapping")
FIELDS = {"designs": [], "design": 0, "plan_proposal": None, "sample": None, "ideas": [], "dismissed": [], "paused": "", "pace": None,
          "read_for": "", "base_rev": "", "checked": "", "columns": {}}
bulk = {}  # pid -> (stamp, data) so the big file is read only when it changed


def path(pid, kind=""):
    if not re.fullmatch(r"[a-f0-9]{10}", pid):
        raise HTTPException(404, "No such project")
    return STORE / f"{pid}{kind}.json"


def load(pid):
    file = path(pid)
    if not file.exists():
        raise HTTPException(404, "No such project")
    p = {**FIELDS, **json.loads(file.read_text(encoding="utf-8"))}
    if "sources" not in p:
        if bulk.get(pid, ("",))[0] != p["stamp"]:
            bulk[pid] = (p["stamp"], json.loads(path(pid, ".data").read_text(encoding="utf-8")))
        p.update(bulk[pid][1])
        # Lists and maps that grow get their own copy. The things inside them are never changed in place.
        p["readings"], p["mapping"], p["sources"] = dict(p["readings"]), dict(p["mapping"]), list(p["sources"])
    return p


def put(file, content):
    temp = file.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
    temp.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    for wait in (0.05, 0.2, 0.5, 1, 0):
        try:
            return temp.replace(file)
        except PermissionError:  # Windows: someone is reading it right now
            if not wait:
                raise
            time.sleep(wait)


def settle(p):
    """A waiting change, and the answers made with it, only count for the graph they were made on."""
    if p["proposal"] and p["proposal"].get("at") != engine.version(p):
        p["proposal"] = None
    waiting = (p["proposal"] or {}).get("id")
    for a in p["answers"]:
        if a.get("trial") and a.get("for") != waiting or a.get("verdict") == "untouched" and a.get("for") != waiting:
            for k in ("trial", "verdict", "difference", "for"):
                a.pop(k, None)


def save(p):
    settle(p)
    p["saved"] = time.time()
    data = {k: p[k] for k in BULK}
    stamp = engine.digest(p["base_rev"], [s["id"] for s in p["sources"]], sorted(p["readings"]), p["mapping"], [len(s.get("text_chunks", [])) for s in p["sources"]])
    if p.get("stamp") != stamp or not path(p["id"], ".data").exists():
        put(path(p["id"], ".data"), data)
        p["stamp"] = stamp
        bulk[p["id"]] = (stamp, {**data, "readings": dict(data["readings"]), "mapping": dict(data["mapping"]), "sources": list(data["sources"])})
    put(path(p["id"]), {k: v for k, v in p.items() if k not in BULK})


def lock(pid):
    return locks.setdefault(pid, threading.Lock())


def busy(pid):
    return jobs.get(pid, {}).get("state") == "running"


class change:
    """with change(pid) as p: ...  loads, lets you edit, saves. Refuses while the AI is working."""

    def __init__(self, pid):
        self.pid = pid

    def __enter__(self):
        if busy(self.pid):
            raise HTTPException(409, "The AI is still working on this project. Wait for it to finish.")
        lock(self.pid).acquire()
        try:
            self.p = load(self.pid)
        except Exception:
            lock(self.pid).release()
            raise
        return self.p

    def __exit__(self, kind, *_):
        try:
            if kind is None:
                save(self.p)
        finally:
            lock(self.pid).release()


def start(pid, label, work):
    """Run a slow step in the background. The page polls /job for progress."""
    with lock(pid):
        load(pid)
        if busy(pid):
            raise HTTPException(409, "The AI is still working on this project. Wait for it to finish.")
        job = jobs[pid] = {"state": "running", "label": label, "done": 0, "total": 0, "error": "", "result": None, "began": time.time()}

    def tell(text, done, total):
        job.update(label=text, done=done, total=total)

    def run():
        p = None
        try:
            with lock(pid):
                p = load(pid)
                usage = Usage(p["usage"])
                try:
                    job["result"] = work(p, usage, tell)
                finally:
                    p["usage"] = usage.total
                    save(p)
            job["state"] = "done"
        except LLMError as error:
            job.update(state="error", error=str(error))
        except Exception as error:
            import traceback

            traceback.print_exc()
            job.update(state="error", error=f"Something broke: {type(error).__name__}: {str(error)[:200]}")

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


def publish(p, only_if_needed=False):
    """Copy to Neo4j in the background. The app keeps working when Neo4j is off."""
    pid, g, chunks = p["id"], engine.current(p), [c for s in p["sources"] for c in engine.chunks_of(s)]
    stamp = neo_state[pid] = {"state": "saving"}

    def run():
        try:
            with neo_lock:
                if neo_state.get(pid) is stamp:  # a newer version may already be waiting
                    if not only_if_needed or not neo.complete(pid, g, chunks):
                        neo.publish(pid, g, chunks)
            stamp["state"] = "saved"
        except neo.SearchModelError as error:
            stamp.update(state="words", detail=str(error))
        except Exception as error:
            stamp.update(state="off", detail=str(error)[:200])

    threading.Thread(target=run, daemon=True).start()


neo_lock = threading.Lock()


def search(p):
    """Finds passages for a question: by meaning through Neo4j, and by plain words."""
    def look(question):
        words = engine.keyword_chunks(p, question)
        try:
            found = neo.search(p["id"], question) if p["built"] and neo.CHOICE != "none" and any(engine.chunks_of(s) for s in p["sources"]) else {"chunks": [], "nodes": [], "how": "words"}
        except Exception as error:
            if isinstance(error, neo.SearchModelError):
                neo_state[p["id"]] = {"state": "words", "detail": str(error)}
            found = {"chunks": [], "nodes": [], "how": "words"}
        return {**found, "chunks": list(dict.fromkeys(found["chunks"] + words))[:6]}

    return look


derived = {}


def looks(p, g):
    """Checks over the whole graph, kept until the graph changes."""
    key = engine.digest(engine.version(p), p["dismissed"])
    if derived.get(p["id"], ("",))[0] != key:
        _, near = engine.index(g)
        side = lambda i: {"id": i, "name": g.nodes[i]["name"], "label": g.nodes[i]["label"], "links": len(near.get(i, ()))}
        kinds, links = {}, {}
        for n in g.nodes.values():
            kinds[n["label"]] = kinds.get(n["label"], 0) + 1
        for e in g.edges.values():
            k = (g.nodes[e["from"]]["label"], e["type"], g.nodes[e["to"]]["label"])
            links[k] = links.get(k, 0) + 1
        found = engine.findings(p, g)
        derived[p["id"]] = (key, {
            "choices": choices(g), "kinds": kinds, "links": [{"from": a, "type": t, "to": b, "count": n} for (a, t, b), n in links.items()],
            "lookalikes": [{**x, "a": side(x["a"]), "b": side(x["b"])} for x in G.lookalikes(g)],
            # The steps behind a choice can be long, so the page only gets the labels.
            "findings": [{**f, "choices": [c["label"] for c in f["choices"]]} for f in found[:30]], "findings_total": len(found),
        })
    return derived[p["id"]][1]


def choices(g):
    """The details that sort things into groups, with their values, so a click can move a thing to another group."""
    out = {}
    for n in g.nodes.values():
        for k in ("kind", "area", "level"):
            if n["props"].get(k):
                out.setdefault(n["label"], {}).setdefault(k, set()).add(n["props"][k])
    return {label: {k: sorted(v) for k, v in keys.items() if 1 < len(v) <= 20} for label, keys in out.items()}


def ties(g, near, members):
    """Another way to sort things: by the one thing of another kind that most of them connect to."""
    out = {}
    for i in members:
        for j in set(near.get(i, ())):
            if g.nodes[j]["label"] != g.nodes[i]["label"]:
                out.setdefault(g.nodes[j]["label"], {}).setdefault(i, []).append(g.nodes[j]["name"])
    return {label: {i: v[0] for i, v in had.items() if len(v) == 1} for label, had in out.items()
            if sum(len(v) == 1 for v in had.values()) >= .8 * len(members) and len(members) > 3
            and 1 < len({v[0] for v in had.values()}) <= max(4, len(members) * 3 // 4)}


def items(p, g, ids):
    names = {s["id"]: s["name"] for s in p["sources"]}
    proof = lambda many: [{**e, "source": names.get(e["source"], "")} if "source" in e else e for e in many]
    ids = {i for i in ids if i in g.nodes}
    _, near = engine.index(g)
    return {"nodes": [{**{k: v for k, v in g.nodes[i].items() if k != "proof"}, "evidence": proof(g.nodes[i]["evidence"]), "links": len(near.get(i, ())),
                       "conflicts": {k: [x["value"] for x in v] for k, v in g.nodes[i].get("conflicts", {}).items()}} for i in ids],
            "edges": [{**e, "evidence": proof(e["evidence"])} for e in g.edges.values() if e["from"] in ids and e["to"] in ids]}


def view(p):
    """What the page needs. Leaves out raw data and AI readings."""
    g = engine.current(p) if p["built"] else None
    out = {k: p[k] for k in ("id", "name", "problem", "stage", "built", "summary", "missing", "questions", "review", "proposal", "usage", "positions",
                             "failed", "design", "plan_proposal", "ideas", "paused")}
    out["designs"] = [{k: d[k] for k in ("name", "idea", "good_for", "leaves_out")} for d in p["designs"]]
    out["sources"] = [
        {"id": s["id"], "name": s["name"], "kind": s["kind"], "note": s["note"],
         "size": len(s["rows"]) if s["kind"] == "table" else len(s["text"]), "columns": s.get("columns", []),
         "sample": {"columns": s["columns"][:6], "rows": [[r[c][:60] for c in s["columns"][:6]] for r in s["rows"][:4]]} if s["kind"] == "table" else s["text"][:420],
         "read": (s["id"] in p["mapping"]) if s["kind"] == "table" else all(c["id"] in p["readings"] for c in engine.chunks_of(s))}
        for s in p["sources"]
    ]
    out["reads"] = sum(c["id"] not in p["readings"] for s in p["sources"] for c in engine.chunks_of(s)) + sum(s["kind"] == "table" and s["id"] not in p["mapping"] for s in p["sources"])
    out["schema"] = g.schema if g else p["schema"]
    out["edits"] = [{"id": e["id"], "summary": e["summary"], "rules": e.get("rules", []), "at": e["at"], "off": bool(e.get("off")),
                     "skipped": g.skipped.get(e["id"], 0) if g else 0, "effect": e.get("effect", "")} for e in p["edits"]]
    now = engine.version(p)
    trim = lambda a: {k: v for k, v in a.items() if k not in ("specs", "key")}
    out["goals"] = [{**trim(x), "stale": bool(x.get("answer")) and x.get("at") != now, "confirmed": "" if not x.get("confirmed") else "now" if x["confirmed"]["answer"] == x.get("answer") else "before"} for x in p["goals"]]
    out["answers"] = [{**trim(a), "stale": a.get("at") != now} for a in p["answers"]]
    if p["proposal"]:
        out["proposal"] = {k: v for k, v in p["proposal"].items() if k != "ops"} | {"size": len(p["proposal"]["ops"])}
    if not p["built"]:
        out["mapping"] = [{"id": s["id"], "name": s["name"], "columns": s["columns"], "nodes": p["mapping"][s["id"]]["nodes"],
                           "edges": p["mapping"][s["id"]]["edges"], "loose": [x["key"] for x in engine.loose(p["mapping"][s["id"]], p["schema"])]} for s in p["sources"] if s["id"] in p["mapping"]]
        out["estimate"] = engine.estimate(p)
        fits = p["sample"] and p["sample"]["of"] == engine.digest(p["schema"], p["mapping"])
        out["sample"] = {"nodes": list(p["sample"]["nodes"].values()), "edges": list(p["sample"]["edges"].values()), "held": p["sample"].get("held", []),
                         "dropped": p["sample"]["dropped"][:20]} if fits else None
    if g:
        out.update(looks(p, g))
        out["overview"] = len(g.nodes) > MAP
        out.update({"nodes": [], "edges": []} if out["overview"] else items(p, g, g.nodes))
        out["dropped"] = g.dropped[:50]
    out["neo"], out["neo_detail"] = (neo_state.get(p["id"], {}).get(k, "") for k in ("state", "detail"))
    return out


# ---------- pages ----------
@app.get("/")
def home():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/api/projects")
def list_projects():
    found = []
    for file in STORE.glob("*.json"):
        if file.name.endswith(".data.json"):
            continue
        try:
            p = json.loads(file.read_text(encoding="utf-8"))
            found.append({"id": p["id"], "name": p["name"], "problem": p["problem"], "stage": p["stage"], "saved": p["saved"]})
        except (json.JSONDecodeError, KeyError):
            continue
    return sorted(found, key=lambda x: -x["saved"])


async def collect(files, text):
    sources = []
    for f in files:
        if not f.filename:
            continue
        raw = await f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise HTTPException(400, f"{f.filename} is over 50 MB")
        try:
            found = read_file(f.filename, raw)
        except ValueError as error:
            raise HTTPException(400, str(error) if f.filename in str(error) else f"{f.filename} couldn't be read: {error}")
        except Exception as error:
            raise HTTPException(400, f"{f.filename} couldn't be read. Is the file damaged? ({type(error).__name__})")
        if not any(s.get("text") or s.get("rows") for s in found):
            raise HTTPException(400, f"{f.filename} is empty")
        sources += found
    if text.strip():
        sources += read_paste(text)
    return sources


@app.post("/api/projects")
async def create(problem: str = Form(...), text: str = Form(""), files: list[UploadFile] = File(default=[])):
    if not problem.strip():
        raise HTTPException(400, "Write what you want to find out first")
    sources = await collect(files, text)
    if not sources:
        raise HTTPException(400, "Add some data: a file or pasted text")
    pid = uuid.uuid4().hex[:10]
    save({**FIELDS,
        "id": pid, "name": problem.strip()[:50], "problem": problem.strip(), "stage": "new", "built": False, "summary": "",
        "missing": [], "sources": sources, "questions": [], "schema": {"labels": [], "relationships": []}, "goals": [],
        "mapping": {}, "readings": {}, "base": {"nodes": {}, "edges": {}, "dropped": []}, "edits": [], "asked": [],
        "review": [], "proposal": None, "answers": [], "positions": {}, "usage": {}, "failed": 0,
    })
    start(pid, "Looking through your data", lambda p, usage, tell: engine.understand(p, usage))
    return {"id": pid}


@app.post("/api/sample")
def sample():
    folder = HERE / "sample"
    return {"problem": (folder / "problem.txt").read_text(encoding="utf-8").strip(), "files": [
        {"name": f.name, "text": f.read_text(encoding="utf-8")} for f in sorted(folder.iterdir()) if f.name != "problem.txt"]}


@app.get("/api/projects/{pid}")
def get(pid: str):
    p = load(pid)
    # The search model may have been switched, or Neo4j may have been off the last time.
    if p["built"] and not busy(pid) and neo_state.get(pid, {}).get("state") not in ("saving", "saved"):
        publish(p, only_if_needed=True)
    return view(p)


@app.delete("/api/projects/{pid}")
def delete(pid: str):
    if busy(pid):
        raise HTTPException(409, "The AI is still working on this project. Wait for it to finish.")
    path(pid).unlink(missing_ok=True)
    path(pid, ".data").unlink(missing_ok=True)
    bulk.pop(pid, None)
    derived.pop(pid, None)

    def forget():
        try:
            with neo_lock:
                neo.remove(pid)
        except Exception:
            pass

    threading.Thread(target=forget, daemon=True).start()
    return {"ok": True}


@app.get("/api/projects/{pid}/job")
def job(pid: str):
    j = jobs.get(pid) or {"state": "idle"}
    return {**j, "seconds": int(time.time() - j["began"]) if "began" in j else 0, "neo": neo_state.get(pid, {}).get("state", ""), "neo_detail": neo_state.get(pid, {}).get("detail", "")}


# ---------- the steps ----------
@app.post("/api/projects/{pid}/understand")
def again(pid: str):
    return start(pid, "Looking through your data", lambda p, usage, tell: engine.understand(p, usage))


@app.post("/api/projects/{pid}/answers")
def answers(pid: str, body: dict):
    given = body.get("answers", [])

    def work(p, usage, tell):
        for q, a in zip(p["questions"], given):
            q["answer"] = str(a).strip()[:1000]
        engine.plan(p, usage)
        save(p)
        sample_too(p, usage, tell)

    return start(pid, "Designing your knowledge graph", work)


def sample_too(p, usage, tell):
    """A failed sample is no reason to lose the plan."""
    try:
        engine.try_out(p, usage, tell)
    except LLMError as error:
        p["sample"] = None
        return {"warning": f"The plan is ready, but the sample didn't work: {error}"}


def planning(p):
    if p["built"] or p["stage"] != "plan":
        raise HTTPException(400, "The graph is built. Change it through feedback instead.")


@app.put("/api/projects/{pid}/plan")
def set_plan(pid: str, body: dict):
    """Changes the user made by hand to the plan."""
    with change(pid) as p:
        planning(p)
        set_columns(p, body.get("columns", []))
        try:
            p["schema"] = engine.clean_schema(body["schema"])
        except (KeyError, TypeError):
            raise HTTPException(400, "That plan isn't complete")
        p["goals"] = [engine.goal(str(q).strip()) for q in body.get("goals", []) if str(q).strip()]
        for d in p["designs"][p["design"] : p["design"] + 1]:
            d["schema"], d["goals"] = p["schema"], [g["question"] for g in p["goals"]]
        if p.get("read_for") == engine.digest(p["schema"]):
            engine.draw_sample(p)
    return view(p)


def set_columns(p, wanted):
    """Which column names a thing, and which one holds its ID. Kept, so a later change to the plan doesn't lose it."""
    for x in wanted:
        source = next((s for s in p["sources"] if s["id"] == x.get("table")), None)
        plan = p["mapping"].get(x.get("table"))
        if not source or not plan or not 0 <= int(x.get("node", -1)) < len(plan["nodes"]):
            continue
        nodes = [dict(n) for n in plan["nodes"]]
        node = nodes[int(x["node"])]
        new = {k: x[k] if x.get(k) in source["columns"] else "" for k in ("name_column", "id_column")}
        if (new["name_column"] or new["id_column"]) and any(node[k] != new[k] for k in new):
            node.update(new)
            p["mapping"][source["id"]] = {**plan, "nodes": nodes}
            p["columns"] = {**p["columns"], f"{source['id']} {engine.nth(nodes, int(x['node']))}": new}


@app.post("/api/projects/{pid}/plan/choose")
def choose_plan(pid: str, body: dict):
    with change(pid) as p:
        planning(p)
        i = int(body.get("design", 0))
        if not 0 <= i < len(p["designs"]):
            raise HTTPException(400, "No such design")
        engine.choose(p, i)
    return view(p)


@app.post("/api/projects/{pid}/plan/discuss")
def discuss_plan(pid: str, body: dict):
    text = str(body.get("text", "")).strip()[:4000]
    if not text:
        raise HTTPException(400, "Write what should change in the plan")
    return start(pid, "Reworking the plan", lambda p, usage, tell: engine.discuss(p, text, usage))


@app.post("/api/projects/{pid}/plan/decide")
def decide_plan(pid: str, body: dict):
    with change(pid) as p:
        planning(p)
        new = p["plan_proposal"]
        if new and body.get("accept") and new["lines"]:
            p["schema"] = new["schema"]
            p["goals"] = [engine.goal(q) for q in new["goals"]]
            for d in p["designs"][p["design"] : p["design"] + 1]:
                d["schema"], d["goals"] = new["schema"], new["goals"]
        p["plan_proposal"] = None
    return view(p)


@app.post("/api/projects/{pid}/plan/try")
def try_plan(pid: str):
    return start(pid, "Trying the plan on your data", lambda p, usage, tell: engine.try_out(p, usage, tell))


def check(p, usage, tell):
    """Test the goals, and carry out merges the user already confirmed in an answer."""
    merges = engine.review(p, usage, tell, search(p))
    g = engine.trial(p)
    todo = [(m, G.describe(m, g)) for m in merges]
    done = [(m, line) for m, line in todo if g.apply(m)]
    if done:
        add_edit(p, "answers", "From your answers: " + "; ".join(line for _, line in done), [m for m, _ in done])
        save(p)
        publish(p)


@app.post("/api/projects/{pid}/build")
def build(pid: str, body: dict):
    fresh = bool(body.get("fresh"))

    def work(p, usage, tell):
        if not p["schema"]["labels"]:
            raise LLMError("The plan needs at least one kind of thing.")
        engine.build(p, usage, tell, save, fresh)
        save(p)
        if not p["built"]:
            return {"warning": p["paused"]}
        publish(p)
        if p["paused"]:
            return {"warning": p["paused"]}
        try:
            check(p, usage, tell)
        except LLMError as error:
            p["review"], p["ideas"] = [], []
            return {"warning": f"The graph is built, but the check failed: {error}"}

    return start(pid, "Building", work)


@app.post("/api/projects/{pid}/review")
def review(pid: str):
    return start(pid, "Testing the graph", check)


@app.post("/api/projects/{pid}/goals")
def set_goals(pid: str, body: dict):
    """Add or remove a test question, or say whether its answer is right."""
    with change(pid) as p:
        q = str(body.get("question", "")).strip()[:1000]
        old = next((x for x in p["goals"] if x["question"] == q), None)
        if body.get("remove"):
            p["goals"] = [x for x in p["goals"] if x is not old]
        elif "right" in body and old:
            old.pop("confirmed", None)
            if body["right"]:
                old["confirmed"] = {k: old.get(k) for k in ("answer", "used")}
        elif q and not old:
            asked = next((a for a in reversed(p["answers"]) if a["question"] == q), None)
            p["goals"].append({**engine.goal(q), **({k: v for k, v in asked.items() if k not in ("before", "verdict", "difference", "trial", "for")} if asked else {})})
    return view(p)


# ---------- looking around ----------
@app.post("/api/projects/{pid}/map")
def see(pid: str, body: dict):
    """The things a page asks for, and the connections between them."""
    p = load(pid)
    if not p["built"]:
        raise HTTPException(400, "The graph isn't built yet")
    g = engine.current(p)
    _, near = engine.index(g)
    ids = [i for i in map(str, body.get("ids", [])) if i in g.nodes][:MAP]
    first = lambda i: (-len(near.get(i, ())), i)  # the most connected first
    if body.get("around") in g.nodes:
        here, groups = body["around"], {}
        for e in g.edges.values():
            if here in (e["from"], e["to"]):
                out = e["from"] == here
                other = e["to"] if out else e["from"]
                groups.setdefault((e["type"], "out" if out else "in", g.nodes[other]["label"]), set()).add(other)
        more, told = [], []
        for (t, way, label), members in sorted(groups.items(), key=lambda x: (len(x[1]), x[0])):
            key = f"{t}|{way}|{label}"
            if body.get("group"):
                if body["group"] != key:
                    continue
                shown = True
            else:  # small branches open by themselves, a big one waits for a click
                shown = not more or len(more) + len(members) <= (OPEN if len(groups) <= 4 else OPEN // 2)
            part = sorted(members, key=first)[:MAP - 1] if shown else []
            more += part
            told.append({"key": key, "type": t, "way": way, "label": label, "total": len(members), "ids": part})
        # Worked out, not saved: the same kind of things that turn up in the same places, such as skills used in the same projects
        beside = []
        if not body.get("group"):
            kinds = Counter(n["label"] for n in g.nodes.values())
            shared, mine = Counter(), g.nodes[here]["label"]
            via = Counter()
            for mid in set(near.get(here, ())):
                if g.nodes[mid]["label"] == mine or kinds[g.nodes[mid]["label"]] < 2:
                    continue
                for other in set(near.get(mid, ())):
                    if other != here and g.nodes[other]["label"] == mine:
                        shared[other] += 1
                        via[g.nodes[mid]["label"]] += 1
            best = sorted((i for i, n in shared.items() if n > 1), key=lambda i: (-shared[i] / len(near[i]) ** .5, i))[:8]
            beside = [{"id": i, "name": g.nodes[i]["name"], "shared": shared[i], "via": via.most_common(1)[0][0]} for i in best]
        return {**items(p, g, [here, *more]), "place": {"groups": told, "beside": beside}}
    if body.get("kind"):
        members = sorted((i for i, n in g.nodes.items() if n["label"] == body["kind"]), key=first)
        shown, own, touch = members[:MAP], set(members), {}
        for i in shown:
            for j in set(near.get(i, ())) - own:
                touch[j] = touch.get(j, 0) + 1
        # What a small kind connects to comes along, except something that nearly all of them share
        beside = [j for j, n in touch.items() if len(shown) == 1 or n < .8 * len(shown)]
        if len(shown) + len(beside) > OPEN:
            beside = []
        return {**items(p, g, shown + beside), "place": {"total": len(members), "ties": ties(g, near, members)}}
    return items(p, g, ids)


@app.get("/api/projects/{pid}/find")
def find(pid: str, q: str = ""):
    p = load(pid)
    if not p["built"] or not q.strip():
        return []
    g, want = engine.current(p), G.norm(q)
    exact = [i for i, n in g.nodes.items() if any(want in G.norm(x) for x in (n["name"], *n.get("aliases", []), n["props"].get("code", "")))]
    exact.sort(key=lambda i: (not G.norm(g.nodes[i]["name"]).startswith(want), len(g.nodes[i]["name"])))
    return [{"id": i, "name": g.nodes[i]["name"], "label": g.nodes[i]["label"], "code": g.nodes[i]["props"].get("code", "")} for i in list(dict.fromkeys(exact[:7] + engine.find(g, q, 7)))[:7]]


@app.post("/api/projects/{pid}/sources")
async def add_sources(pid: str, text: str = Form(""), files: list[UploadFile] = File(default=[])):
    sources = await collect(files, text)
    if not sources:
        raise HTTPException(400, "Add a file or some text")
    with change(pid) as p:
        p["sources"] += sources
        if p["proposal"]:  # answers can now rest on other passages, so it has to be tested again
            p["proposal"].update(id=uuid.uuid4().hex[:8], compare=None)
    return view(p)


@app.delete("/api/projects/{pid}/sources/{sid}")
def drop_source(pid: str, sid: str):
    with change(pid) as p:
        if len(p["sources"]) < 2:
            raise HTTPException(400, "A project needs at least one source")
        p["sources"] = [s for s in p["sources"] if s["id"] != sid]
        p["mapping"].pop(sid, None)
        if p["built"]:
            engine.rebase(p)
    if p["built"]:
        publish(p)
    return view(p)


# ---------- improving the graph ----------
def add_edit(p, by, summary, ops, rules=()):
    was = engine.current(p)
    p["edits"].append({"id": uuid.uuid4().hex[:8], "at": time.time(), "by": by, "summary": summary, "ops": ops, "rules": list(rules)})
    now = engine.current(p)
    said = [f"{abs(b - a):,} {'more' if b > a else 'fewer'} {word if abs(b - a) != 1 else word[:-1]}" for word, a, b in
            (("things", len(was.nodes), len(now.nodes)), ("connections", len(was.edges), len(now.edges))) if a != b]
    p["edits"][-1]["effect"] = ", ".join(said)
    p["proposal"] = None


@app.post("/api/projects/{pid}/feedback")
def feedback(pid: str, body: dict):
    text = str(body.get("text", "")).strip()[:4000]
    if not text:
        raise HTTPException(400, "Write what should change")

    def work(p, usage, tell):
        engine.refine(p, text, body.get("selected", []), usage)
        if body.get("question"):
            p["asked"].append(body["question"])
            p["proposal"]["question"] = body["question"]

    return start(pid, "Working out what to change", work)


@app.post("/api/projects/{pid}/finding")
def finding(pid: str, body: dict):
    """Preview a fix that code suggested, or put it aside. No AI involved."""
    with change(pid) as p:
        g = engine.current(p)
        found = next((f for f in engine.findings(p, g) if f["id"] == body.get("id")), None)
        if not found:
            raise HTTPException(400, "That's already settled. Reload the page.")
        if body.get("dismiss"):
            p["dismissed"].append(found["id"])
        else:
            choice = found["choices"][int(body.get("choice", 0))]
            preview(p, g, choice["ops"])
    return view(p)


def preview(p, g, ops):
    after, lines, good = engine.trial(p), [], []
    for op in ops:
        line = G.describe(op, after) if len(lines) < 40 else ""
        if after.apply(op):
            good.append(op)
            lines += [line] if line else []
    if not good:
        raise HTTPException(400, "That doesn't change anything any more. Reload the page.")
    if len(good) > len(lines):
        lines.append(f"and {len(good) - len(lines):,} more like these")
    engine.propose(p, g, after, good, lines)


@app.post("/api/projects/{pid}/compare")
def compare(pid: str):
    """Answer the test questions with and without the change that is waiting."""
    def work(p, usage, tell):
        if not p["proposal"] or not p["proposal"]["ops"]:
            raise LLMError("There is no change waiting")
        engine.compare(p, usage, tell, search(p))

    return start(pid, "Answering your questions before and after", work)


@app.post("/api/projects/{pid}/proposal")
def decide(pid: str, body: dict):
    with change(pid) as p:
        found = p["proposal"]
        if not found:
            raise HTTPException(400, "There is no suggestion waiting")
        if body.get("accept") and (found["ops"] or found["rules"]):
            title = "; ".join(found["lines"][:3]) + (f" and {len(found['lines']) - 3} more" if len(found["lines"]) > 3 else "")
            was = engine.version(p)
            add_edit(p, "chat" if found["feedback"] else "suggestion", title or f"New rule: {found['rules'][0]}", found["ops"], found["rules"])
            p["edits"][-1]["lines"] = found["lines"][:40]
            p["review"] = [q for q in p["review"] if q["question"] != found.get("question")]
            p["ideas"] = [x for x in p["ideas"] if x["instruction"] != found["feedback"]]
            # The comparison already answered the test questions on the new graph.
            rows, now = {r["question"]: r for r in found.get("compare") or []}, engine.version(p)
            for x in p["goals"]:
                row = rows.get(x["question"])
                if row and "after" in row:
                    x.update(row["after"], at=now)
                elif row and x.get("at") == was:
                    x["at"] = now
            for a in p["answers"]:
                if a.get("for") != found["id"] or a.get("at") != was:
                    continue
                a.pop("for")
                if a.get("trial"):
                    before = {k: a.get(k) for k in ("answer", "status", "used", "unsure", "missing")}
                    a.update(a.pop("trial"), before=before, at=now)
                else:  # the change didn't touch it
                    a.pop("verdict", None)
                    a["at"] = now
        p["proposal"] = None
    if body.get("accept"):
        publish(p)
    return view(p)


@app.post("/api/projects/{pid}/skip")
def skip(pid: str, body: dict):
    with change(pid) as p:
        q = str(body.get("question", ""))
        p["asked"].append(q)
        p["review"] = [x for x in p["review"] if x["question"] != q]
    return view(p)


@app.post("/api/projects/{pid}/edit")
def edit(pid: str, body: dict):
    """A direct change from a click: no AI involved."""
    with change(pid) as p:
        ops = [engine.to_op(o) for o in body.get("ops", [])]
        if not ops or None in ops:
            raise HTTPException(400, "That change isn't complete")
        g = engine.trial(p)
        summary = "; ".join(G.describe(o, g) for o in ops)
        if not all([g.apply(o) for o in ops]):
            raise HTTPException(400, "That didn't change anything. The graph may have moved on: reload the page.")
        add_edit(p, "click", summary, ops)
    publish(p)
    return view(p)


@app.post("/api/projects/{pid}/undo")
def undo(pid: str):
    with change(pid) as p:
        if not p["edits"]:
            raise HTTPException(400, "Nothing to undo")
        p["edits"].pop()
        p["proposal"] = None
    publish(p)
    return view(p)


@app.post("/api/projects/{pid}/edits/{eid}")
def switch(pid: str, eid: str, body: dict):
    """Turn any earlier change off or on. The others are replayed without it."""
    with change(pid) as p:
        e = next((e for e in p["edits"] if e["id"] == eid), None)
        if not e:
            raise HTTPException(404, "No such change")
        e["off"] = bool(body.get("off"))
        p["proposal"] = None
    publish(p)
    return view(p)


@app.post("/api/projects/{pid}/positions")
def positions(pid: str, body: dict):
    if busy(pid):
        return {"ok": False}
    with change(pid) as p:
        p["positions"] = {str(k): [float(v[0]), float(v[1])] for k, v in body.items()}
    return {"ok": True}


@app.post("/api/projects/{pid}/ask")
def ask(pid: str, body: dict):
    question = str(body.get("question", "")).strip()[:1000]
    if not question:
        raise HTTPException(400, "Write a question")

    def work(p, usage, tell):
        g, look = engine.current(p), search(p)
        old = next((a for a in p["answers"] if a["question"] == question), None)
        if p["proposal"] and p["proposal"]["ops"]:
            # A change is waiting: show what it would do to this answer.
            row = engine.compare(p, usage, tell, look, [question])[0]
            new = {**row["before"], "question": question}
            if "after" in row:
                new.update(trial=row["after"], verdict=row["verdict"], difference=row["difference"])
            else:
                new["verdict"] = "untouched"
            new["for"] = p["proposal"]["id"]
        else:
            tell("Working out what to count", 0, 0)
            specs = old["specs"] if old and old.get("specs") is not None and old.get("at") == engine.version(p) else engine.plan_counts(p, g, [question], usage)[0]
            tell("Answering", 0, 0)
            new = engine.answer(p, g, question, specs, look(question), usage)
            if old and old.get("at") != engine.version(p):
                new["before"] = {k: old.get(k) for k in ("answer", "status", "used", "unsure", "missing")}
                engine.judge([(new, {**new["before"], "status": old.get("status") or new["status"]}, new, None)], usage)
        new["at"] = engine.version(p)
        p["answers"] = ([a for a in p["answers"] if a is not old] + [new])[-20:]

    return start(pid, "Searching the graph", work)


@app.get("/api/projects/{pid}/export")
def export(pid: str):
    p = load(pid)
    g = engine.current(p)
    data = {"name": p["name"], "problem": p["problem"], "schema": g.schema, "rules": engine.all_rules(p), "goals": p["goals"],
            "nodes": list(g.nodes.values()), "relationships": list(g.edges.values())}
    return Response(json.dumps(data, indent=2, ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="graph-{pid}.json"'})


@app.get("/api/status")
def status():
    return {"neo4j": neo.alive(), "ai": llm.ready(), "provider": llm.provider(), "model": llm.MODEL, "embedder": neo.CHOICE}


def warm_up():
    """Load the search model now, so the first question isn't slow."""
    try:
        if neo.CHOICE != "none":
            neo.embed(["ready"])
    except Exception:
        pass  # Ask still works without it, from the sources


threading.Thread(target=warm_up, daemon=True).start()
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

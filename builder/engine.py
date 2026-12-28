"""The steps that need the AI: ask questions, plan, read, check, refine, answer."""

import hashlib
import json
import math
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import get_close_matches
from os import getenv

from . import counts as C
from . import graph as G
from .llm import LimitReached, LLMError, ask
from .sources import chunk_text

PARALLEL = max(1, int(getenv("KB_PARALLEL", "4")))
FULL_VIEW = 1000  # up to this many things, the AI sees the whole graph
SAMPLE_ROWS, SAMPLE_CHUNKS = 12, 3

# ---------- small helpers for JSON schemas ----------
STR = {"type": "string"}


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def arr(items):
    return {"type": "array", "items": items}


def pick(*values):
    return {"type": "string", "enum": list(values)}


PROPS = arr(obj(key=STR, value=STR))
QUESTION = obj(question=STR, why=STR, options=arr(STR))
SCHEMA = {
    "labels": arr(obj(name=STR, description=STR, identity=STR, properties=arr(obj(name=STR, meaning=STR)))),
    "relationships": arr(obj(**{"from": STR, "type": STR, "to": STR, "description": STR})),
}
WHERE = arr(obj(label=STR, via=arr(STR), prop=STR, test=pick(*C.TESTS), value=STR))
SPEC = dict(count=STR, where=WHERE, group_by=arr(obj(label=STR, via=arr(STR), prop=STR, unit=pick(*C.UNITS))), number=STR)


def data(text):
    return "<data>\n" + text.replace("</data>", "") + "\n</data>"


def digest(*parts):
    return hashlib.sha1(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:12]


def chunks_of(source):
    return chunk_text(source["text"]) if source["kind"] == "text" else source.get("text_chunks", [])


def data_sample(sources, budget=14000):
    """A fair look at every source, short enough for one call."""
    share, parts = max(600, budget // max(1, len(sources))), []
    for s in sources:
        if s["kind"] == "table":
            head = [f"TABLE id={s['id']} name={s['name']} rows={len(s['rows'])}"]
            for c in s["columns"]:
                values = [r[c] for r in s["rows"] if r[c]]
                few = list(dict.fromkeys(values))[:5]
                head.append(f"- column {json.dumps(c, ensure_ascii=False)}: {len(set(values))} different values, e.g. {json.dumps([v[:80] for v in few], ensure_ascii=False)}")
            parts.append("\n".join(head)[:share])
        else:
            text = s["text"]
            if len(text) > share:
                third = share // 3
                mid = len(text) // 2
                text = f"{text[:third]}\n[...]\n{text[mid:mid + third]}\n[...]\n{text[-third:]}"
            parts.append(f"TEXT id={s['id']} name={s['name']} length={len(s['text'])}\n{text}")
    return data("\n\n".join(parts))


def background(p):
    lines = [f"The user's problem: {p['problem']}"]
    for q in p["questions"]:
        if q.get("answer"):
            lines.append(f"Asked: {q['question']} They answered: {q['answer']}")
    rules = all_rules(p)
    if rules:
        lines.append("Rules the user gave. Always follow them:\n" + "\n".join(f"- {r}" for r in rules))
    return "\n".join(lines)


def all_rules(p):
    return [r for e in p["edits"] if not e.get("off") for r in e.get("rules", [])]


def schema_text(schema):
    lines = ["Kinds of things:"]
    for x in schema["labels"]:
        lines.append(f"- {x['name']}: {x.get('description', '')}" + (f" One is told from another by: {x['identity']}." if x.get("identity") else ""))
        lines += [f"    detail {d['name']}: {d.get('meaning', '')}" for d in x.get("properties", [])]
    lines.append("Allowed connections:")
    lines += [f"- {r['from']} {r['type']} {r['to']}: {r.get('description', '')}" for r in schema["relationships"]]
    return "\n".join(lines)


# ---------- step 1: understand and ask ----------
def understand(p, usage):
    out = ask(
        f"""{background(p)}

{data_sample(p['sources'])}

We will turn this data into a knowledge graph that helps with the problem.
1. title: a name for this project, at most 5 words.
2. summary: two sentences on what the data holds and what it can say about the problem.
3. questions: 2 to 5 questions for the user. Ask only what you can't learn from the data and what
   would change the graph: what matters most, what an unclear word or column means, which source to
   trust when two disagree, how much detail to keep. For each, say in one sentence why it matters
   and give 2 to 4 short possible answers.
4. missing: up to 3 kinds of extra data that would help, one short line each. Empty if none.""",
        obj(title=STR, summary=STR, questions=arr(QUESTION), missing=arr(STR)),
        usage,
    )
    p["name"] = out["title"].strip()[:60] or p["name"]
    p["summary"], p["missing"] = out["summary"], out["missing"][:3]
    p["questions"] = [{**q, "answer": ""} for q in out["questions"][:5]]
    p["stage"] = "questions"


# ---------- step 2: plan the graph ----------
DESIGN_RULES = """- 3 to 8 labels, singular, PascalCase, each with a one-line description a beginner understands.
- identity: what makes one of them unique, in a few words, such as "order number".
- properties: the details to keep on it, named in lower case, each with a short meaning. Only what the data holds.
- Relationship types in UPPER_SNAKE_CASE, read as a sentence: Person WORKS_AT Place.
- Include only what the data supports and the problem needs. Dates, amounts and statuses are
  properties of a thing, not labels, unless the problem is about them.
- goals: 3 to 5 questions the finished graph must answer to solve the problem. Make them concrete."""


def plan(p, usage):
    out = ask(
        f"""{background(p)}

{data_sample(p['sources'])}

Suggest knowledge graphs that could solve this problem.
Give 2 or 3 designs that differ in a way the user would care about, such as what sits at the centre or how
much detail is kept. Put the one you recommend first. For each:
- name: at most 4 words. idea: one sentence on how it looks at the problem.
- good_for: one sentence on what it answers well. leaves_out: one sentence on what it can't tell you.
{DESIGN_RULES}""",
        obj(designs=arr(obj(name=STR, idea=STR, good_for=STR, leaves_out=STR, **SCHEMA, goals=arr(STR)))),
        usage,
    )
    p["designs"] = [
        {"name": d["name"], "idea": d["idea"], "good_for": d["good_for"], "leaves_out": d["leaves_out"],
         "schema": clean_schema(d), "goals": [x for x in d["goals"] if x.strip()][:6]}
        for d in out["designs"][:3]
    ]
    p["designs"] = [d for d in p["designs"] if d["schema"]["labels"]]
    if not p["designs"]:
        raise LLMError("The AI didn't come up with a usable plan. Try again.")
    p["stage"] = "plan"
    choose(p, 0)


def choose(p, i):
    d = p["designs"][i]
    p["design"], p["schema"], p["plan_proposal"] = i, json.loads(json.dumps(d["schema"])), None
    p["goals"] = [goal(q) for q in d["goals"]]


def goal(question):
    return {"question": question, "status": "", "answer": ""}


def clean_schema(raw):
    labels, rels = {}, {}
    for x in raw["labels"]:
        name = re.sub(r"\W+", "", str(x["name"]).strip())
        if name:
            details = {}
            for d in x.get("properties") or []:
                title = str(d.get("name", "")).strip()[:40]
                if title and G.norm(title) not in ("name", "id", "project"):
                    details.setdefault(G.norm(title), {"name": title, "meaning": str(d.get("meaning", ""))[:200]})
            labels[name] = {"name": name, "description": str(x.get("description", "")), "identity": str(x.get("identity", ""))[:120], "properties": list(details.values())}
    for r in raw["relationships"]:
        a, b = (re.sub(r"\W+", "", str(r[k])) for k in ("from", "to"))
        if a in labels and b in labels and str(r["type"]).strip():
            kind = G.rel_name(r["type"])
            rels[(a, kind, b)] = {"from": a, "type": kind, "to": b, "description": str(r.get("description", ""))}
    return {"labels": list(labels.values()), "relationships": list(rels.values())}


def discuss(p, text, usage):
    """The user says in words what should change in the plan. They see the difference before it counts."""
    out = ask(
        f"""{background(p)}

{data_sample(p['sources'])}

The plan so far:
{schema_text(p['schema'])}
Questions it must answer:
{chr(10).join('- ' + g['question'] for g in p['goals'])}

The user says about this plan: {text}

Return the whole plan with their change made. Keep everything they didn't ask to change exactly as it is.
{DESIGN_RULES}
reply: one or two sentences on what you changed and what that means for the answers. If the data can't support
what they ask, say so and leave the plan as it is. If they asked a question, answer it here.""",
        obj(reply=STR, **SCHEMA, goals=arr(STR)),
        usage,
    )
    schema, goals = clean_schema(out), [x.strip() for x in out["goals"] if x.strip()][:8]
    p["plan_proposal"] = {"feedback": text, "reply": out["reply"], "schema": schema, "goals": goals,
                          "lines": plan_changes(p["schema"], [g["question"] for g in p["goals"]], schema, goals) if schema["labels"] else []}


def plan_changes(old, old_goals, new, new_goals):
    lines = []
    a, b = ({x["name"]: x for x in s["labels"]} for s in (old, new))
    lines += [f"Add {n}" for n in b if n not in a] + [f"Remove {n}" for n in a if n not in b]
    for n in b:
        if n in a:
            x, y = ({d["name"] for d in s[n].get("properties", [])} for s in (a, b))
            lines += [f"Keep {d} on {n}" for d in sorted(y - x)] + [f"Drop {d} from {n}" for d in sorted(x - y)]
    x, y = ({(r["from"], r["type"], r["to"]) for r in s["relationships"]} for s in (old, new))
    lines += [f"Add {' '.join(r)}" for r in sorted(y - x)] + [f"Remove {' '.join(r)}" for r in sorted(x - y)]
    lines += [f"New question: {q}" for q in new_goals if q not in old_goals] + [f"Drop the question: {q}" for q in old_goals if q not in new_goals]
    return lines


def try_out(p, usage, tell):
    """Fill the plan with a few real rows and passages, so the user judges facts instead of a diagram."""
    freshen(p)
    todo = [s for s in p["sources"] if s["kind"] == "table" and s["id"] not in p["mapping"]]
    if todo:
        tell("Matching your columns to the plan", 0, 0)
        map_tables(p, todo, p["schema"], usage)
    all_chunks = [(s, c) for s in p["sources"] for c in chunks_of(s)]
    step = max(1, len(all_chunks) // SAMPLE_CHUNKS)
    some = [(s, c) for s, c in all_chunks[::step][:SAMPLE_CHUNKS] if c["id"] not in p["readings"]]
    if some:
        tell("Reading a few pieces of your text", 0, len(some))
        read_all(p, some, p["schema"], usage, tell, {})
    draw_sample(p)


def draw_sample(p):
    few = [{**s, "rows": s["rows"][:SAMPLE_ROWS]} if s["kind"] == "table" else s for s in p["sources"]]
    p["sample"] = {**G.assemble(few, p["readings"], p["mapping"], p["schema"], chunks_of, G.code_index(p["sources"], p["mapping"])), "of": digest(p["schema"], p["mapping"])}


def freshen(p):
    """Readings made for another plan don't count for this one."""
    key = digest(p["schema"])
    if not p["built"] and p.get("read_for") != key:
        p["readings"], p["mapping"] = {}, {}
        p["read_for"] = key


def estimate(p):
    """How much reading is left, from the pace measured on the sample."""
    left = sum(c["id"] not in p["readings"] for s in p["sources"] for c in chunks_of(s))
    pace = p.get("pace") or {"seconds": 12, "cost": 0.02}
    return {"pieces": left, "rows": sum(len(s.get("rows", [])) for s in p["sources"]),
            "seconds": round(left * pace["seconds"] / PARALLEL) + (0 if p["built"] else 40), "cost": round(left * pace["cost"], 2)}


# ---------- step 3: read the data ----------
def build(p, usage, tell, keep, fresh=False):
    schema = current(p).schema if p["built"] else p["schema"]
    freshen(p)
    if fresh:
        p["readings"], p["mapping"] = {}, {}
    todo = [s for s in p["sources"] if s["kind"] == "table" and s["id"] not in p["mapping"]]
    if todo:
        tell("Working out what each table column means", 0, 0)
        map_tables(p, todo, schema, usage)
    # Later readings reuse names that are already in the graph, so fewer doubles appear.
    known = {n["name"]: n["label"] for n in current(p).nodes.values()} if p["built"] and not fresh else {}
    left = list({c["id"]: (s, c) for s in p["sources"] for c in chunks_of(s) if c["id"] not in p["readings"]}.values())
    p["paused"] = ""
    if left:
        tell("Reading the text", 0, len(left))
        failed = read_all(p, left, schema, usage, tell, known, keep)
        p["failed"] = failed
    else:
        p["failed"] = 0
    if p["paused"] and not p["built"]:
        return  # everything read so far is kept; the user can carry on later
    tell("Putting the graph together", 0, 0)
    rebase(p, schema)
    p["built"], p["stage"], p["proposal"], p["sample"] = True, "graph", None, None


def read_all(p, todo, schema, usage, tell, known, keep=None):
    """Reads pieces in parallel and saves as it goes. Returns how many could not be read."""
    failed, done, began, spent = {}, 0, time.time(), usage.total["cost"] if usage else 0
    pool = ThreadPoolExecutor(PARALLEL)
    try:
        jobs = {pool.submit(read_chunk, p, s, c, schema, usage, known): c["id"] for s, c in todo}
        for n, job in enumerate(as_completed(jobs), 1):
            try:
                p["readings"][jobs[job]] = job.result()
                done += 1
            except LimitReached as error:
                p["paused"] = str(error)
                break
            except LLMError as error:
                failed[jobs[job]] = str(error)
                if len(failed) >= 5 and not done:
                    raise
            tell("Reading the text", n, len(todo))
            if keep and n % 8 == 0:
                keep(p)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if done:
        p["pace"] = {"seconds": round((time.time() - began) * min(PARALLEL, len(todo)) / done, 1),
                     "cost": round(((usage.total["cost"] if usage else 0) - spent) / done, 4)}
    if failed and not done and not p.get("paused"):
        raise LLMError(next(iter(failed.values())))
    if p.get("paused") and not done and not p["readings"]:
        raise LimitReached(p["paused"])
    return len(failed)


def rebase(p, schema=None):
    schema = schema or (current(p).schema if p["built"] else p["schema"])
    p["base"] = G.assemble(p["sources"], p["readings"], p["mapping"], schema, chunks_of)
    p["base_rev"] = digest(time.time())


_graphs = {}


def version(p, edits=None):
    active = [[e["ops"], e.get("rules", [])] for e in (p["edits"] if edits is None else edits) if not e.get("off")]
    return digest(p.get("base_rev", ""), p["schema"], active)


def current(p):
    """The graph as it stands. Shared and cached: don't change it. Use trial() for that."""
    key = version(p)
    old = _graphs.get(p["id"])
    if not old or old[0] != key:
        if len(_graphs) > 8:
            _graphs.pop(next(iter(_graphs)), None)
        old = _graphs[p["id"]] = (key, trial(p))
    return old[1]


def trial(p, ops=()):
    g = G.replay(p["base"], p["schema"], p["edits"])
    for op in ops:
        g.apply(op)
    return g


def read_chunk(p, source, chunk, schema, usage, known=()):
    labels = [x["name"] for x in schema["labels"]]
    types = sorted({r["type"] for r in schema["relationships"]}) or ["RELATED_TO"]
    words = set(G.norm(chunk["text"]).split())
    here = [f"{name} ({label})" for name, label in dict(known).items() if any(len(w) > 3 and w in words for w in G.norm(name).split())][:120]
    names = "\nAlready in the graph. If this piece clearly means one of these, use that exact name:\n" + data("; ".join(here)) + "\n" if here else ""
    return ask(
        f"""{background(p)}

{schema_text(schema)}
{names}
Read this piece of "{source['name']}" and list what it says.
- entities: every named or clearly identifiable thing of the kinds above. Use the fullest name
  given in this piece, spelled as it is there. props: only the details listed for that kind, with the
  value as written in the text. Leave out a detail the text doesn't give.
- facts: connections between those entities, only of the allowed kinds. "from" and "to" must be
  names from your entities list, in the direction shown above.
- quote: copy the exact words from the text that prove it, at most 25 words. Code compares each quote
  with the text and throws out whatever doesn't match.
- Add only what the text states. Don't guess. Leave out plans, wishes and negations ("X does not supply Y").
  Empty lists are fine.

{data(chunk['text'])}""",
        obj(
            entities=arr(obj(name=STR, label=pick(*labels), props=PROPS, quote=STR)),
            facts=arr(obj(**{"from": STR, "type": pick(*types), "to": STR, "quote": STR})),
        ),
        usage,
    )


def loose(plan, schema):
    """Columns that became things but connect to nothing, although the plan has a connection that could fit."""
    used = {x for e in plan["edges"] for x in (e["from"], e["to"])}
    label = {n["key"]: n["label"] for n in plan["nodes"]}
    out = []
    for key, kind in label.items():
        others = {v for k, v in label.items() if k != key}
        fits = [f"{r['from']} {r['type']} {r['to']}" for r in schema["relationships"] if (r["from"] == kind and r["to"] in others) or (r["to"] == kind and r["from"] in others)]
        if key not in used and fits:
            out.append({"key": key, "label": kind, "fits": fits})
    return out


def nth(nodes, i):
    """Names the i-th thing of a table in a way that survives mapping it again: 'Person 2' is its second person."""
    return f"{nodes[i]['label']} {sum(n['label'] == nodes[i]['label'] for n in nodes[: i + 1])}"


def map_tables(p, tables, schema, usage, note=""):
    labels = [x["name"] for x in schema["labels"]]
    none = "Use an empty string for none."
    before = [{"table": s["name"], **{k: p["mapping"][s["id"]][k] for k in ("nodes", "edges")}} for s in p["sources"] if s["id"] in p["mapping"]]
    earlier = "\nTables mapped before. Stay consistent with them:\n" + data(json.dumps(before, ensure_ascii=False)[:6000]) + "\n" if before else ""
    out = ask(
        f"""{background(p)}

{schema_text(schema)}

{data_sample(tables, 24000)}
{earlier}
Say how each table turns into the graph. Code will apply your plan to every row.
For each table give:
- nodes: the things one row describes. key: a short unique name for it inside this table. label.
  name_column: the column with its readable name. id_column: the column with its code, if there is
  one, so that tables can be joined. {none} One of the two columns is required.
  If different rows can share a name but are different things, an id_column is a must.
  split: the separator if one cell lists several names. {none}
  props: columns that describe this thing. key: the detail's name from the plan above, spelled the same.
- edges: connections between those keys, only of the allowed kinds and in the allowed direction.
  Connect every key that an allowed connection fits. A row that names two things is itself the evidence
  that they belong together, so don't leave one out because of a remark in the text.
- text_columns: columns with whole sentences worth reading as text. Usually empty.{note}""",
        obj(tables=arr(obj(
            table_id=STR,
            nodes=arr(obj(key=STR, label=pick(*labels), name_column=STR, id_column=STR, split=STR, props=arr(obj(key=STR, column=STR)))),
            edges=arr(obj(**{"from": STR, "type": STR, "to": STR})),
            text_columns=arr(STR),
        ))),
        usage,
    )
    plans = {t["table_id"]: t for t in out["tables"]}
    for s in tables:
        t = plans.get(s["id"])
        if not t:
            raise LLMError(f"The AI skipped the table {s['name']}. Try again.")
        cols = set(s["columns"])
        for n in t["nodes"]:
            n["name_column"] = n["name_column"] if n["name_column"] in cols else ""
            n["id_column"] = n["id_column"] if n["id_column"] in cols else ""
            n["props"] = [x for x in n["props"] if x["column"] in cols]
        t["nodes"] = [n for n in t["nodes"] if n["name_column"] or n["id_column"]]
        for i, n in enumerate(t["nodes"]):  # what the user picked by hand wins
            n.update(p.get("columns", {}).get(f"{s['id']} {nth(t['nodes'], i)}", {}))
        label = {n["key"]: n["label"] for n in t["nodes"]}
        rules = {(r["from"], r["type"], r["to"]) for r in schema["relationships"]}
        edges = []
        for e in t["edges"]:
            a, b, kind = e["from"], e["to"], G.rel_name(e["type"])
            if a not in label or b not in label:
                continue
            if (label[a], kind, label[b]) not in rules and (label[b], kind, label[a]) in rules:
                a, b = b, a
            if (label[a], kind, label[b]) in rules:
                edges.append({"from": a, "type": kind, "to": b})
        t["edges"] = edges
        p["mapping"][s["id"]] = t
        text = [c for c in t["text_columns"] if c in cols]
        first = next((n["name_column"] or n["id_column"] for n in t["nodes"]), "")
        lines = [f"{r.get(first, '')}: " + " ".join(r[c] for c in text if r[c]) for r in s["rows"] if any(r[c] for c in text)]
        s["text_chunks"] = chunk_text("\n\n".join(lines)) if text else []
    if not note:
        # A column that ends up connected to nothing is lost for every question, so ask once more about those.
        again = [(s, loose(p["mapping"][s["id"]], schema)) for s in tables]
        again = [(s, x) for s, x in again if x]
        if again:
            told = "\n".join(f"- table {s['name']}, key {x['key']} ({x['label']}). Allowed: {'; '.join(x['fits'])}" for s, many in again for x in many)
            map_tables(p, [s for s, _ in again], schema, usage, "\n\nAn earlier try left these without any connection, so their data couldn't be used. Connect them where it is true:\n" + told)


# ---------- the graph as text for the AI ----------
def index(g):
    """Which things contain which word. Made once per graph."""
    if not hasattr(g, "words"):
        g.words, g.near = {}, {}
        for i, n in g.nodes.items():
            text = " ".join([n["name"], *n.get("aliases", []), n["props"].get("code", "")])
            for w in set(G.norm(text).split()):
                g.words.setdefault(w, []).append(i)
        for e in g.edges.values():
            g.near.setdefault(e["from"], []).append(e["to"])
            g.near.setdefault(e["to"], []).append(e["from"])
    return g.words, g.near


def find(g, text, limit=40):
    """Things whose names share words with the text. Rare words weigh more, and small typos still match."""
    words, near = index(g)
    score = Counter()
    for w in set(G.norm(text).split()):
        hits = [w] if w in words else get_close_matches(w, words, 2, 0.84) if len(w) > 4 and len(words) < 60000 else []
        for h in hits:
            if len(words[h]) > max(200, len(g.nodes) * 0.2):
                continue
            for i in words[h]:
                score[i] += math.log(1 + len(g.nodes) / len(words[h])) * (1 if h == w else 0.6) / math.sqrt(len(G.norm(g.nodes[i]["name"]).split()) or 1)
    return [i for i, _ in sorted(score.items(), key=lambda x: (-x[1], -len(near.get(x[0], ())), x[0]))[:limit]]


def graph_text(g, words="", focus=(), limit=FULL_VIEW):
    """Lines like 'n3 [Person] Ada Finch' and 'n3 WORKS_AT n7'. Returns text and handle -> id."""
    chosen = list(g.nodes)
    if len(chosen) > limit:
        _, near = index(g)
        core = list(dict.fromkeys([i for i in focus if i in g.nodes] + find(g, words, limit // 4)))[: limit // 2]
        if len(core) < 10:
            core += sorted(chosen, key=lambda i: -len(near.get(i, ())))[: limit // 4]
        picked, layer = dict.fromkeys(core), core
        for reach in (15, 5):  # neighbours, then theirs; a busy thing brings only a few along
            layer = [b for a in layer for b in near.get(a, ())[:reach] if b not in picked]
            picked.update(dict.fromkeys(layer))
        chosen = list(picked)[:limit]
    handle = {id: f"n{k}" for k, id in enumerate(chosen, 1)}
    lines = []
    for id, h in handle.items():
        n = g.nodes[id]
        extra = "; ".join(f"{k}: {v[:120]}" for k, v in n["props"].items())
        extra += "".join(f"; sources disagree on {k}: {' or '.join(x['value'][:60] for x in v)}" for k, v in n.get("conflicts", {}).items())
        also = f" (also called {', '.join(n['aliases'])})" if n.get("aliases") else ""
        lines.append(f"{h} [{n['label']}] {n['name']}{also}" + (f" | {extra}" if extra else ""))
    lines.append("")
    lines += [f"{handle[e['from']]} {e['type']} {handle[e['to']]}" for e in g.edges.values() if e["from"] in handle and e["to"] in handle]
    note = "" if len(chosen) == len(g.nodes) else f"(This is a part: {len(chosen)} of {len(g.nodes)} things. Never count from it.)\n"
    return data(note + "\n".join(lines)), {h: i for i, h in handle.items()}


# ---------- step 4: answer from the graph (GraphRAG), with code doing the counting ----------
def plan_counts(p, g, questions, usage):
    """Which counts would help each question. Returns one list of count requests per question."""
    walker, specs, wrong = C.Walker(g), [[] for _ in questions], ""
    if not g.nodes:
        return specs
    listed = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
    for attempt in (1, 2):
        out = ask(
            f"""{background(p)}

{schema_text(g.schema)}

What the graph holds:
{data(C.fields(g, walker))}

Questions:
{listed}

List the counts that would help answer these. Code will run them over the whole graph.
- question: its number. count: the label to count.
- where: conditions, all of which must hold. label is the kind of thing the detail is on, prop is the
  detail, or empty for its name. value must be spelled as shown above. For "over" and "under", write dates as 2026-03-31.
- group_by: up to 2 things to split the count by, such as {{label: "City", via: [], prop: "", unit: ""}} for each
  city's name. unit "month" or "year" groups a date.
- via: the connection types to follow from the counted thing to that label, in order. Leave it empty if there is
  only one way to get there.
- number: a detail of the counted things to add up and average, or empty.
Each group already shows "matching of all" with the percentage, so one count also gives the share.
At most 3 counts per question, and none for a question that needs no counting.{wrong}""",
            obj(counts=arr(obj(question={"type": "integer"}, **SPEC))),
            usage,
        )
        errors = []
        for x in out["counts"][:24]:
            i, spec = x["question"] - 1, {k: x[k] for k in SPEC}
            if not 0 <= i < len(questions):
                continue
            result = C.count(g, spec, walker)
            if result["error"]:
                errors.append(f"- question {i + 1}, counting {spec['count']}: {result['error']}")
            elif len(specs[i]) < 3 and spec not in specs[i]:
                specs[i].append(spec)
        if not errors or attempt == 2:
            return specs
        wrong = "\n\nThese requests from your last try didn't work. Send only corrected versions of them, or leave them out:\n" + "\n".join(errors)


NOTHING = {"chunks": [], "nodes": [], "how": "none"}


def corrections(p, material, waiting=None):
    """What the user corrected and that matters for this material. The sources still hold the old wording, so an
    answer that also reads the sources must be told."""
    told = [(e.get("lines") or e["summary"].split("; ")) + list(e.get("rules", [])) for e in p["edits"] if not e.get("off")]
    if waiting:
        told.append(waiting["lines"] + waiting["rules"])
    words, out = set(G.norm(material).split()), []
    for line in reversed([x for lines in told for x in lines if not x.startswith("Allow ")]):
        own = {w for w in G.norm(line).split() if len(w) > 2} - {"add", "remove", "delete", "every", "where", "now", "and", "any", "added", "later", "merge", "into", "set", "the", "more"}
        if len(own & words) >= min(2, len(own)):
            out.append(line)
    return list(dict.fromkeys(out))[:40]


def evidence(p, g, question, specs, found, waiting=None):
    """Everything an answer may rest on. The digest tells whether a change to the graph touches this question."""
    walker = C.Walker(g)
    results = [C.count(g, s, walker) for s in specs]
    counts = "\n".join(r["text"] for r in results if r["text"])
    text, ids = graph_text(g, question, [i for r in results for i in r["about"]] + found["nodes"], limit=FULL_VIEW if len(g.nodes) <= FULL_VIEW else 150)
    fixes = corrections(p, f"{question} {chr(10).join(found['chunks'])}", waiting)
    return {"text": text, "ids": ids, "counts": counts, "chunks": found["chunks"], "fixes": fixes, "key": digest(question, text, counts, found["chunks"], fixes)}


def keyword_chunks(p, question, limit=3):
    """Plain word search over the sources. Catches exact names and codes that a meaning search can miss."""
    chunks = [c["text"] for s in p["sources"] for c in chunks_of(s)]
    if len(chunks) <= limit:
        return chunks
    want = {w for w in G.norm(question).split() if len(w) > 2}
    sets = [set(G.norm(c).split()) for c in chunks]
    seen = Counter(w for s in sets for w in s & want)
    score = [sum(math.log(1 + len(chunks) / seen[w]) for w in s & want) for s in sets]
    best = sorted(range(len(chunks)), key=lambda i: -score[i])[:limit]
    return [chunks[i] for i in best if score[i] > 0]


def answer(p, g, question, specs, found, usage, ev=None):
    """found = what the vector search returned: {'chunks': [...], 'nodes': [...]}"""
    ev = ev or evidence(p, g, question, specs, found)
    prompt = f"""{background(p)}

Facts from the graph:
{ev['text']}

Exact counts over the whole graph, made by code:
{data(ev['counts'] or 'none')}

Passages from the sources:
{data(chr(10).join(ev['chunks']) or 'none')}

Corrections by the user, newest first. They are right, even where a passage says otherwise. Facts they removed are wrong,
so leave those out of the answer:
{data(chr(10).join(ev['fixes']) or 'none')}

Question: {question}

Answer in one to four sentences, using only what is above. Every number must come from the counts or be written
in the facts or passages: never count or add up yourself. If something isn't there, say that it isn't. If sources
disagree, say so.
status: "yes" if this fully answers the question, "partly", or "no".
used: the handles (n3) of the things your answer rests on, in the order you walked through them.
missing: if you can't fully answer, one sentence on what data would. Otherwise empty."""
    shape = obj(answer=STR, status=pick("yes", "partly", "no"), used=arr(STR), missing=STR)
    out = ask(prompt, shape, usage)
    unsure = unsupported(out["answer"], prompt)
    if unsure:
        out = ask(prompt + f"\n\nYour last answer contained {', '.join(unsure)}, which isn't in the material above. Answer again without it.", shape, usage)
        unsure = unsupported(out["answer"], prompt)
    ids = ev["ids"]
    return {"question": question, "answer": plain(out["answer"], ids, g), "missing": plain(out["missing"], ids, g), "status": out["status"],
            "used": list(dict.fromkeys(ids[h] for h in out["used"] if h in ids)), "unsure": unsure, "counts": ev["counts"],
            "specs": specs, "key": ev["key"], "how": found["how"]}


CALENDAR = set("january february march april may june july august september october november december monday tuesday wednesday thursday friday saturday sunday".split())


def numbers_in(text):
    return [x.replace(",", "") for x in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", re.sub(r"\bn\d+\b", " ", text))]


def unsupported(reply, material):
    """Numbers and names in a reply that appear nowhere in what the AI was shown."""
    have = {float(x) for x in numbers_in(material)}
    whole = {x.lstrip("0") or "0" for x in re.findall(r"\d+", re.sub(r"\bn\d+\b", " ", material))}
    bad = []
    for x in dict.fromkeys(numbers_in(reply)):
        places = len(x.partition(".")[2])
        if x.lstrip("0") not in whole and not any(round(h, places) == float(x) for h in have):
            bad.append(x)
    words = set(G.norm(material).split())
    run, end = [], -1  # neighbouring words that start with a capital make one name

    def check():
        lost = [w for w in G.norm(re.sub(r"[’']s\b", "", " ".join(run))).split() if len(w) > 2 and w not in words and w not in CALENDAR]
        if lost:
            bad.append(" ".join(run))

    for m in re.finditer(r"[^\W\d_][\w’'-]*", reply):
        if run and (not m[0][0].isupper() or reply[end : m.start()] != " "):
            check()
            run = []
        # The first word of a sentence has a capital anyway, so it says nothing.
        first = m.start() == 0 or re.search(r"[.!?:\n][\s\"”)]*$|[“\"(]$", reply[: m.start()])
        if m[0][0].isupper() and not first:
            run.append(m[0])
        end = m.end()
    check()
    return list(dict.fromkeys(bad))[:6]


def plain(text, ids, g):
    """Swap any leftover handle such as n12 for the real name."""
    return re.sub(r"\bn\d+\b", lambda m: g.nodes[ids[m[0]]]["name"] if m[0] in ids else m[0], text)


# ---------- step 5: test the graph, and suggest improvements ----------
def review(p, usage, tell, search):
    """Answers every test question, then asks what would improve the graph. Returns merges the user already confirmed."""
    g = current(p)
    if not g.nodes:
        p["review"], p["ideas"] = [], []
        return []
    goals, at = p["goals"], version(p)
    tell("Planning what to count", 0, 0)
    fresh = [x for x in goals if "specs" not in x or x.get("at") != at]
    for x, specs in zip(fresh, plan_counts(p, g, [x["question"] for x in fresh], usage) if fresh else []):
        x["specs"] = specs
    found = [search(x["question"]) for x in goals]
    tell("Testing your questions", 0, len(goals))
    with ThreadPoolExecutor(PARALLEL) as pool:
        jobs = {pool.submit(answer, p, g, x["question"], x["specs"], f, usage): x for x, f in zip(goals, found)}
        for n, job in enumerate(as_completed(jobs), 1):
            jobs[job].update(job.result(), at=at)
            tell("Testing your questions", n, len(goals))
    tell("Looking for gaps", 0, 0)
    text, ids = graph_text(g, " ".join(x["question"] for x in goals))
    results = "\n".join(f"- {x['question']} [{x['status']}] {x['answer']} {x['missing']}" for x in goals)
    asked = "\n".join(f"- {q}" for q in p["asked"][-30:]) or "- none"
    out = ask(
        f"""{background(p)}

{schema_text(g.schema)}

What the graph holds:
{data(C.fields(g))}

The graph{' (shown in part to keep this short; nothing is missing, so never ask for the rest)' if len(g.nodes) > FULL_VIEW else ''}:
{text}

How it did on the test questions:
{data(results)}

A. questions: up to 3 questions whose answers would most improve this graph and that only the user can answer.
Look for facts that contradict each other and gaps behind any "partly" or "no". Give the names involved, one
sentence on why it matters, 2 to 4 short possible answers, and the handles (like n3) it is about.
Don't repeat these, which were asked before:
{asked}

B. ideas: up to 3 changes to the graph itself that would make its answers better, using only data it already
holds: a kind of thing or detail that is in the way, two things that mean the same, a connection pointing the
wrong way. title: at most 8 words. why: one sentence. instruction: the exact change, written as the user would say it.
Empty if the graph is fine as it is.

C. merges: pairs of handles that are the same thing, only where the user's own answers or rules above
already say so. keep is the fuller name. Usually empty.""",
        obj(
            questions=arr(obj(question=STR, why=STR, options=arr(STR), about=arr(STR))),
            ideas=arr(obj(title=STR, why=STR, instruction=STR)),
            merges=arr(obj(keep=STR, drop=STR)),
        ),
        usage,
    )
    tidy = lambda x: plain(x, ids, g)
    p["review"] = [
        {"question": tidy(q["question"]), "why": tidy(q["why"]), "options": [tidy(o) for o in q["options"][:4]], "about": [ids[h] for h in q["about"] if h in ids]}
        for q in out["questions"][:3]
    ]
    p["ideas"] = [{k: tidy(x[k]) for k in ("title", "why", "instruction")} for x in out["ideas"][:3] if x["instruction"] not in p["asked"]]
    pairs = [{"op": "merge", "node": ids[m["keep"]], "other": ids[m["drop"]], "note": "from your answers"}
             for m in out["merges"] if m["keep"] in ids and m["drop"] in ids]
    return [m for m in pairs if frozenset((m["node"], m["other"])) not in g.apart and m["node"] != m["other"]]


def findings(p, g):
    """Problems that code can see in the whole graph, each with ready-made choices."""
    out, name = [], lambda i: g.nodes[i]["name"]
    source = {s["id"]: s["name"] for s in p["sources"]}

    def where(ev):
        e = (ev or [{}])[0]
        return source.get(e.get("source"), "you") + (f", row {e['row']}" if e.get("row") else "")

    for i, n in g.nodes.items():
        for key, seen in n.get("conflicts", {}).items():
            out.append({"id": f"conflict {i} {key}", "title": f"Which {key} is right for {n['name']}?", "about": [i],
                        "why": "; ".join(f"{x['value']} ({where(x['evidence'])})" for x in seen[:4]),
                        "choices": [{"label": x["value"][:40], "ops": [{"op": "set_props", "node": i, "props": {key: x["value"]}}]} for x in seen[:4]]})
    patterns = {}
    for d in g.dropped:
        if "from" in d:
            patterns.setdefault((d["from"], d["type"], d["to"]), []).append(d)
    for (a, kind, b), many in sorted(patterns.items(), key=lambda x: -len(x[1]))[:4]:
        ops = [{"op": "allow_relationship", "from_label": a, "type": kind, "to_label": b}] + [{"op": "add_edge", "from": d["a"], "type": kind, "to": d["b"], "note": d["quote"]} for d in many[:200]]
        if (a, kind, b) not in {(r["from"], r["type"], r["to"]) for r in g.schema["relationships"]}:
            out.append({"id": f"pattern {a} {kind} {b}", "title": f"Allow {a} {kind} {b}?", "about": [x for d in many[:6] for x in (d["a"], d["b"]) if x in g.nodes],
                        "why": f"{len(many)} found in your text but left out, because the plan doesn't allow it. For example: {many[0]['text']}.", "choices": [{"label": "Allow it", "ops": ops}]})
    pages = {}
    for h in g.held:
        if h.get("who"):
            pages.setdefault((h["source"], *h["who"]), []).append(h)
    for (page, label, who), many in pages.items():
        me = g.find(G.node_id(label, who))
        ops = [h["op"] for h in many if not me or G.edge_id(g.find(h["op"]["from"]), h["op"]["type"], g.find(h["op"]["to"])) not in g.edges]
        ops = [op for op in ops if all(g.find(op[k]) or op[k] == G.node_id(label, who) for k in ("from", "to"))]
        if ops:
            say = ", ".join(h["text"] for h in many if h["op"] in ops[:3])
            out.append({"id": f"whose {page} {label} {who}", "title": f"Is {source.get(page, 'this page')} about {who}?", "about": [me] if me else [],
                        "why": f"It never gives that name, so {len(ops)} fact{'s were' if len(ops) > 1 else ' was'} left out. For example: {say}.",
                        "choices": [{"label": "Yes, add them", "ops": ([] if me else [{"op": "add_node", "label": label, "name": who}]) + ops}]})
    for h in {h["text"]: h for h in g.held if not h.get("who")}.values():
        op = h["op"]
        there = (op["op"] == "add_node" and G.node_id(op["label"], op["name"]) in g.nodes) or (
            op["op"] == "add_edge" and G.edge_id(g.find(op["from"]) or "", op["type"], g.find(op["to"]) or "") in g.edges) or (
            op["op"] == "set_props" and (not g.find(op["node"]) or set(op["props"]) <= set(g.nodes[g.find(op["node"])]["props"])))
        if not there:
            out.append({"id": f"held {h['text']}", "title": h["text"], "about": [x for x in (g.find(op.get("from", "")), g.find(op.get("to", ""))) if x],
                        "why": f"Left out. {h['why']}" + (f" The AI quoted “{h['quote'][:160]}” from {source.get(h['source'], 'your data')}." if h["quote"] else ""),
                        "choices": [{"label": "It's true, add it", "ops": [op]}]})
    _, near = index(g)
    alone = {}
    for i, n in g.nodes.items():
        if i not in near:
            alone.setdefault(n["label"], []).append(i)
    for label, ids in alone.items():
        total = sum(n["label"] == label for n in g.nodes.values())
        out.append({"id": f"alone {label} {len(ids)}", "title": f"{len(ids)} of {total} {label} things have no connections", "about": ids[:30],
                    "why": "They can't help answer questions about how things relate. For example: " + ", ".join(name(i) for i in ids[:3]) + ".",
                    "ask": f"These {label} things have no connections: {', '.join(name(i) for i in ids[:40])}. Look in the sources for what they connect to and add only the connections the sources state.",
                    "choices": [{"label": "Delete them", "ops": [{"op": "delete_node", "node": i} for i in ids[:2000]]}]})
    return [x for x in out if x["id"] not in p.get("dismissed", [])]


# ---------- step 6: turn feedback into corrections ----------
OPS = ["add_node", "rename", "retype", "set_props", "delete_node", "merge", "keep_apart", "add_edge", "delete_edge",
       "flip_edge", "retype_edge", "move_edge", "allow_label", "allow_relationship", "delete_where", "set_where", "retype_where"]


def refine(p, feedback, selected, usage):
    g = current(p)
    text, ids = graph_text(g, feedback, selected)
    back = {i: h for h, i in ids.items()}
    picked = ", ".join(back[i] for i in selected if i in back) or "nothing"
    out = ask(
        f"""{background(p)}

{schema_text(g.schema)}

What the graph holds:
{data(C.fields(g))}

The graph so far:
{text}

Passages from their sources that may matter here:
{data(chr(10).join(keyword_chunks(p, feedback, 4)) or "(none)")}

The user has selected: {picked}
The user says: {feedback}

Turn what they said into the smallest set of changes. Refer to things by handle (n3). To use a thing
you add in the same reply, refer to it by its exact name. Fill only the fields an op needs and leave the
others as empty strings or lists.
- add_node: name, label, props       - rename: node, name        - retype: node, label
- set_props: node, props (an empty value removes it)             - delete_node: node
- merge: node (the one to keep), other                           - keep_apart: node, other
- add_edge / delete_edge / flip_edge: from, type, to             - retype_edge: from, type, to, new_type
- move_edge: from, type, to, new_from, new_to (also use it to split one thing into two)
- allow_label: label, description    - allow_relationship: from_label, type, to_label, description
- delete_where: label, where         - set_where: label, where, props
- retype_where: label, where, new_label
  Use these when they mean everything of a sort ("all cancelled orders"). where works on the whole graph, also on
  what isn't listed above, and on data added later. In where, label is the kind the detail is on (empty for the
  same kind), prop the detail (empty for the name), value spelled as shown above, via usually empty.
Existing labels and types come first. Add new ones only if nothing fits.
rules: if they said something that should also guide how later text is read, write it as one short rule. Usually empty.
reply: one or two sentences on what you will change. If the request is unclear or you can't find what they
mean, make no changes and ask one clear question there instead.""",
        obj(
            reply=STR,
            changes=arr(obj(**{k: STR for k in ("node", "other", "name", "label", "from", "type", "to", "new_type", "new_from", "new_to", "from_label", "to_label", "new_label", "description")},
                            op=pick(*OPS), props=PROPS, where=WHERE)),
            rules=arr(STR),
        ),
        usage,
    )
    ops, lines, after = [], [], trial(p)
    by_name = {}

    def ref(value):
        return ids.get(value) or by_name.get(G.norm(value)) or next((i for i, n in g.nodes.items() if G.norm(n["name"]) == G.norm(value)), value)

    lost = []
    for c in out["changes"]:
        op = to_op(c, ref)
        if not op:
            continue
        op["note"] = feedback[:300]
        line = G.describe(op, after)
        try:
            worked = after.apply(op)
        except KeyError:
            worked = False
        if worked:
            if op["op"] == "add_node":
                by_name[G.norm(op["name"])] = G.node_id(op["label"], op["name"])
            ops.append(op)
            lines.append(line)
        elif op["op"].endswith("_where"):
            lost.append(C.select(after, {"count": op["label"], "where": op["where"]})[1] or "nothing matches")
    reply = plain(out["reply"], ids, g) + (f" One change couldn't be made: {lost[0]}." if lost else "")
    propose(p, g, after, ops, lines, reply, feedback, [r.strip() for r in out["rules"] if r.strip()])


def propose(p, g, after, ops, lines, reply="", feedback="", rules=()):
    """Work out what a change would do, before the user decides."""
    touched = {i for i in after.nodes if i not in g.nodes or after.nodes[i] != g.nodes[i]}
    touched |= {x for k, e in after.edges.items() if k not in g.edges for x in (e["from"], e["to"])}
    p["proposal"] = {
        "id": digest(time.time(), ops), "at": version(p), "feedback": feedback, "reply": reply, "ops": ops, "lines": lines, "rules": list(rules),
        "touched": sorted(touched)[:300], "gone": [i for i in g.nodes if i not in after.nodes][:300],
        "gone_edges": [k for k in g.edges if k not in after.edges][:300],
        "new_nodes": [{"id": i, "name": n["name"], "label": n["label"]} for i, n in after.nodes.items() if i not in g.nodes][:60],
        "new_edges": [{"id": k, "from": e["from"], "type": e["type"], "to": e["to"]} for k, e in after.edges.items() if k not in g.edges][:120], "impact": impact(p, g, after), "compare": None,
    }


def health(g):
    _, near = index(g)
    return {"Things": len(g.nodes), "Connections": len(g.edges), "Without connections": sum(i not in near for i in g.nodes),
            "Possible doubles": len(G.lookalikes(g, 10**9)), "Sources disagree": sum(len(n.get("conflicts", {})) for n in g.nodes.values())}


def impact(p, g, after):
    """What code can tell at once: the size, the health, and every count your test questions rest on."""
    a, b = health(g), health(after)
    w1, w2, moved = C.Walker(g), C.Walker(after), []
    for x in p["goals"]:
        for s in x.get("specs", []):
            old, new = C.count(g, s, w1), C.count(after, s, w2)
            if old["text"] != new["text"]:
                one, two = (r["text"] or f"Can't be counted: {r['error']}" for r in (old, new))
                x1, x2 = one.split("\n"), two.split("\n")
                moved.append({"question": x["question"], "before": [y for y in x1 if y not in x2][:4], "after": [y for y in x2 if y not in x1][:4]})
    return {"health": [[k, a[k], b[k]] for k in a if a[k] != b[k]], "counts": moved[:8]}


def compare(p, usage, tell, search, questions=()):
    """Answer the test questions with and without the waiting change. Only those it touches are asked again."""
    g, after, rows = current(p), trial(p, p["proposal"]["ops"]), []
    new = [] if questions else [x for x in p["goals"] if x.get("specs") is None]
    if new:
        tell("Planning what to count", 0, 0)
        for x, specs in zip(new, plan_counts(p, g, [x["question"] for x in new], usage)):
            x["specs"] = specs
    tests = p["goals"]
    if questions:
        tests = [{"question": q, "specs": s} for q, s in zip(questions, plan_counts(p, g, questions, usage))]
    at = version(p)

    def one(x, found):
        ev = evidence(p, after, x["question"], x["specs"], found, p["proposal"])
        old = x if x.get("at") == at and x.get("answer") else None
        now = evidence(p, g, x["question"], x["specs"], found)
        if ev["key"] == now["key"]:
            return {"question": x["question"], "verdict": "untouched"} | ({} if old else {"before": answer(p, g, x["question"], x["specs"], found, usage, now)})
        old = old or answer(p, g, x["question"], x["specs"], found, usage, now)
        new = answer(p, after, x["question"], x["specs"], found, usage, ev)
        return {"question": x["question"], "before": old, "after": new}

    found = [search(x["question"]) for x in tests]
    tell("Answering your questions before and after", 0, len(tests))
    with ThreadPoolExecutor(PARALLEL) as pool:
        for n, row in enumerate(pool.map(one, tests, found), 1):
            rows.append(row)
            tell("Answering your questions before and after", n, len(tests))
    keep = ("answer", "status", "used", "unsure", "missing", "counts", "specs", "key", "how")
    right = {x["question"]: x["confirmed"]["answer"] for x in tests if x.get("confirmed")}
    judge([(r, r["before"], r["after"], right.get(r["question"])) for r in rows if "after" in r], usage)
    for r in rows:
        for side in ("before", "after"):
            if side in r:
                r[side] = {k: r[side].get(k) for k in keep}
    if not questions:
        p["proposal"]["compare"] = rows
    return rows


def claims(a):
    """The checkable part of an answer: its numbers and the things it rests on."""
    return set(numbers_in(a["answer"])), set(a["used"])


def judge(rows, usage):
    """Sets r["verdict"] and r["difference"] for (r, old, new, confirmed answer). Code settles what it can prove.
    Claude is only asked whether two wordings say the same, never which one it likes better."""
    open_ = []
    for r, old, new, right in rows:
        if claims(old) == claims(new) and old["status"] == new["status"]:
            r["verdict"], r["difference"] = "same", ""
        else:
            open_.append((r, old, new, right))
    if not open_:
        return
    blocks = "\n\n".join(f"[{i}] Question: {r['question']}\nAnswer A: {old['answer']}\nAnswer B: {new['answer']}\nKnown right answer: {right or '(none)'}" for i, (r, old, new, right) in enumerate(open_))
    try:
        out = ask(
            f"""Compare pairs of answers.
{data(blocks)}

For every pair give:
- n: its number.
- same: "yes" if A and B give the same answer to the question. Ignore wording, order and side remarks. "no" if a fact,
  number or name that answers the question differs, or only one of them answers it.
- difference: if not the same, one plain sentence that starts with "Now it" and says what the second answer says
  differently. The reader doesn't know the letters A and B, so never use them. Else empty.
- a_right, b_right: does it agree with the known right answer on what the question asks? "unknown" if there is none.""",
            obj(pairs=arr(obj(n={"type": "integer"}, same=pick("yes", "no"), difference=STR, a_right=pick("yes", "no", "unknown"), b_right=pick("yes", "no", "unknown")))), usage)
        said = {x["n"]: x for x in out["pairs"]}
    except LLMError:
        said = {}
    for i, (r, old, new, right) in enumerate(open_):
        r["verdict"], r["difference"] = verdict(old, new, said.get(i, {}), bool(right)), said.get(i, {}).get("difference", "")
        if right and r["verdict"] in ("better", "worse") and {said.get(i, {}).get(k) for k in ("a_right", "b_right")} == {"yes", "no"}:
            r["difference"] = ("It now matches" if r["verdict"] == "better" else "It no longer matches") + " the answer you marked right. " + r["difference"]


def verdict(old, new, said, confirmed=False):
    """better and worse need proof: your confirmed answer, or a question that is answered more, or less, than before."""
    a, b = said.get("a_right"), said.get("b_right")
    if confirmed and {a, b} == {"yes", "no"}:
        return "better" if b == "yes" else "worse"
    if said.get("same") == "yes" and "no" not in (old["status"], new["status"]):
        return "same"
    rank = {"no": 0, "partly": 1, "yes": 2}
    x, y = rank.get(old["status"], 0), rank.get(new["status"], 0)
    if y < x:
        return "worse"
    return "better" if y > x and new["used"] and not new["unsure"] else "changed"


NEEDS = {
    "add_node": ["name", "label"], "rename": ["node", "name"], "retype": ["node", "label"], "set_props": ["node"],
    "delete_node": ["node"], "merge": ["node", "other"], "keep_apart": ["node", "other"], "add_edge": ["from", "type", "to"],
    "delete_edge": ["from", "type", "to"], "flip_edge": ["from", "type", "to"], "retype_edge": ["from", "type", "to", "new_type"],
    "move_edge": ["from", "type", "to", "new_from", "new_to"], "allow_label": ["label"], "allow_relationship": ["from_label", "type", "to_label"],
    "delete_where": ["label"], "set_where": ["label"], "retype_where": ["label", "new_label"],
}


def to_op(raw, ref=lambda x: x):
    """Keep only the fields this op uses. Returns None if one is missing."""
    kind = raw.get("op")
    if kind not in NEEDS or any(not str(raw.get(k) or "").strip() for k in NEEDS[kind]):
        return None
    op = {"op": kind}
    for k in NEEDS[kind]:
        op[k] = ref(raw[k]) if k in ("node", "other", "from", "to", "new_from", "new_to") else str(raw[k]).strip()
    for k in ("label", "from_label", "to_label", "new_label"):
        if k in op:
            op[k] = re.sub(r"\W+", "", op[k]) or "Thing"
    if kind.endswith("_where"):
        op["where"] = [{k: t.get(k) or ([] if k == "via" else "") for k in ("label", "via", "prop", "test", "value")} for t in raw.get("where") or [] if t.get("test") in C.TESTS]
        if not op["where"]:
            return None  # "everything" must never be the result of a missing condition
    if kind in ("add_node", "set_props", "set_where"):
        props = raw.get("props") or {}
        op["props"] = {x["key"]: x["value"] for x in props if x["key"]} if isinstance(props, list) else dict(props)
        if kind != "add_node" and not op["props"]:
            return None
    if raw.get("description"):
        op["description"] = str(raw["description"])
    return op

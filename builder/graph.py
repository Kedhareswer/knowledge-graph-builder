"""The graph itself. No AI and no database in here.

The graph you see = what the AI read from the data (base) + every correction you made (edits).
Corrections are kept as a list and replayed, so new data never undoes them.
"""

import copy
from functools import lru_cache
import re
import unicodedata
from difflib import SequenceMatcher


@lru_cache(maxsize=300_000)
def norm(name):
    text = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode() or str(name)
    return re.sub(r"[\W_]+", " ", text.lower()).strip() or str(name).strip().lower()


def node_id(label, name):
    return f"{norm(label)}:{norm(name)}"


def edge_id(a, kind, b):
    return f"{a}|{kind}|{b}"


def rel_name(text):
    return re.sub(r"\W+", "_", text.strip()).strip("_").upper() or "RELATED_TO"


class Graph:
    def __init__(self, schema):
        self.schema = copy.deepcopy(schema)
        self.nodes, self.edges = {}, {}
        self.moved = {}  # id that was merged away -> id that replaced it
        self.apart = set()  # pairs the user said are different
        self.dropped = []  # facts that broke the schema
        self.byname = None  # normalised name -> ids, made when first needed
        self.held = []  # things the AI claimed that its source doesn't back up
        self.skipped = {}  # edit id -> how many of its steps no longer apply

    # ----- filling -----
    def add_node(self, label, name, props=None, evidence=None, id=None):
        id = id or node_id(label, name)
        node = self.nodes.setdefault(id, {"id": id, "label": label, "name": str(name).strip(), "props": {}, "evidence": []})
        for key, value in (props or {}).items():
            if value in (None, "") or norm(key) in ("name", "id", "project"):
                continue
            combine(node, key, value, evidence)
        add_evidence(node, evidence)
        if self.byname is not None:
            self.byname.setdefault(norm(name), set()).add(id)
        return id

    def add_edge(self, a, kind, b, evidence=None):
        if a == b or a not in self.nodes or b not in self.nodes:
            return None
        id = edge_id(a, kind, b)
        edge = self.edges.setdefault(id, {"id": id, "from": a, "type": kind, "to": b, "evidence": []})
        add_evidence(edge, evidence)
        return id

    def fits(self, a, kind, b):
        """1 if the schema allows it, -1 if it only fits backwards, 0 if not at all."""
        la, lb = self.nodes[a]["label"], self.nodes[b]["label"]
        rules = [(r["from"], r["type"], r["to"]) for r in self.schema["relationships"]]
        return 1 if (la, kind, lb) in rules else -1 if (lb, kind, la) in rules else 0

    # ----- corrections -----
    def find(self, ref):
        seen = set()
        while ref in self.moved and ref not in seen:
            seen.add(ref)
            ref = self.moved[ref]
        if ref in self.nodes:
            return ref
        # A later reading may give the same thing another label. Fall back to a unique name.
        name = str(ref).split(":", 1)[-1]
        if self.byname is None:
            self.byname = {}
            for i, n in self.nodes.items():
                self.byname.setdefault(norm(n["name"]), set()).add(i)
        same = [i for i in self.byname.get(name, ()) if i in self.nodes and norm(self.nodes[i]["name"]) == name]
        return same[0] if len(same) == 1 else None

    def apply(self, op):
        """Returns False when the op no longer has anything to act on."""
        kind = op["op"]
        if kind == "add_node":
            self.allow_label(op["label"])
            self.add_node(op["label"], op["name"], op.get("props"), [you(op)])
            return True
        if kind == "allow_label":
            self.allow_label(op["label"], op.get("description", ""))
            return True
        if kind == "allow_relationship":
            self.allow_rel(op["from_label"], rel_name(op["type"]), op["to_label"], op.get("description", ""))
            return True
        if kind == "keep_apart":
            self.apart.add(frozenset((op["node"], op["other"])))
            return True
        if kind in ("delete_where", "set_where", "retype_where"):
            return self.apply_where(op)
        if kind in ("rename", "retype", "set_props", "delete_node", "merge"):
            id = self.find(op["node"])
            if not id:
                return False
            node = self.nodes[id]
            if kind == "rename":
                node["name"] = op["name"].strip()
                self.byname = None
            elif kind == "retype":
                self.allow_label(op["label"])
                node["label"] = op["label"]
            elif kind == "set_props":
                for key, value in op["props"].items():
                    node.get("conflicts", {}).pop(key, None)
                    if value in (None, ""):
                        node["props"].pop(key, None)
                    else:
                        node["props"][key] = str(value)
                        node.setdefault("proof", {})[key] = [you(op)]
            elif kind == "delete_node":
                del self.nodes[id]
                self.edges = {k: e for k, e in self.edges.items() if id not in (e["from"], e["to"])}
            else:
                return self.merge(id, self.find(op["other"]))
            return True
        a, b = self.find(op["from"]), self.find(op["to"])
        if not a or not b:
            return False
        name = rel_name(op["type"])
        if kind == "add_edge":
            self.allow_rel(self.nodes[a]["label"], name, self.nodes[b]["label"])
            return bool(self.add_edge(a, name, b, [you(op)]))
        old = self.edges.pop(edge_id(a, name, b), None)
        if not old:
            return False
        if kind == "delete_edge":
            return True
        if kind == "flip_edge":
            a, b = b, a
        elif kind == "retype_edge":
            name = rel_name(op["new_type"])
        elif kind == "move_edge":
            a, b = self.find(op["new_from"]), self.find(op["new_to"])
            if not a or not b:
                self.edges[old["id"]] = old
                return False
        self.allow_rel(self.nodes[a]["label"], name, self.nodes[b]["label"])
        self.add_edge(a, name, b, old["evidence"])
        return True

    def apply_where(self, op):
        """A change to everything that matches. It is worked out again on every replay, so it covers new data."""
        from .counts import select

        ids, error = select(self, {"count": op["label"], "where": op["where"]})
        if error or not ids:
            return False
        if op["op"] == "delete_where":
            gone = set(ids)
            self.nodes = {k: n for k, n in self.nodes.items() if k not in gone}
            self.edges = {k: e for k, e in self.edges.items() if e["from"] not in gone and e["to"] not in gone}
        elif op["op"] == "retype_where":
            self.allow_label(op["new_label"])
            for i in ids:
                self.nodes[i]["label"] = op["new_label"]
        else:
            for i in ids:
                self.nodes[i]["props"].update(op["props"])
        return True

    def merge(self, keep, drop):
        if not drop or keep == drop:
            return False
        a, b = self.nodes[keep], self.nodes.pop(drop)
        for key, value in b["props"].items():
            if key == "code":
                a["props"].setdefault(key, value)
            else:
                combine(a, key, value, b.get("proof", {}).get(key) or b["evidence"][:1])
        for key, seen in b.get("conflicts", {}).items():
            for x in seen:
                combine(a, key, x["value"], x["evidence"])
        names = [x for x in a.get("aliases", []) + [b["name"]] + b.get("aliases", []) if x != a["name"]]
        a["aliases"] = list(dict.fromkeys(names))
        add_evidence(a, b["evidence"])
        self.moved[drop] = keep
        old, self.edges = self.edges, {}
        for e in old.values():
            self.add_edge(keep if e["from"] == drop else e["from"], e["type"], keep if e["to"] == drop else e["to"], e["evidence"])
        return True

    def allow_label(self, label, description=""):
        if label not in [x["name"] for x in self.schema["labels"]]:
            self.schema["labels"].append({"name": label, "description": description})

    def allow_rel(self, a, kind, b, description=""):
        self.allow_label(a)
        self.allow_label(b)
        if (a, kind, b) not in [(r["from"], r["type"], r["to"]) for r in self.schema["relationships"]]:
            self.schema["relationships"].append({"from": a, "type": kind, "to": b, "description": description})


def same_value(a, b):
    a, b = str(a).strip(), str(b).strip()
    if norm(a) == norm(b):
        return True
    try:
        return float(a.replace(",", "")) == float(b.replace(",", ""))
    except ValueError:
        return False


MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def date_parts(text):
    """(year, month, day) of '2026', 'Sep 2026', '23 Sep 2026' or '2026-09-23'. None when it isn't a date."""
    t = str(text).strip().lower().replace(",", "")
    if m := re.fullmatch(r"((?:19|20)\d\d)(?:-(\d\d))?(?:-(\d\d))?", t):
        return tuple(int(x) if x else None for x in m.groups())
    m = re.fullmatch(r"(?:(\d{1,2}) )?([a-z]{3,9})\.? (?:(\d{1,2}) )?((?:19|20)\d\d)", t)
    if not m or m[2][:3] not in MONTHS:
        return None
    return int(m[4]), MONTHS[m[2][:3]], int(m[1] or m[3]) if m[1] or m[3] else None


def agree(a, b):
    """What to keep when two values don't contradict each other, or None when they do."""
    a, b = str(a).strip(), str(b).strip()
    if same_value(a, b):
        return a
    x, y = date_parts(a), date_parts(b)
    if x and y:  # "Sep 2026" and "2026-09-23" agree: keep the one that says more
        fits = all(p == q or None in (p, q) for p, q in zip(x, y))
        return (a if x.count(None) <= y.count(None) else b) if fits else None
    link = lambda t: re.sub(r"^(https?://)?(www\.)?|/$", "", t.lower())
    if link(a) == link(b):
        return max(a, b, key=len)
    s, t = norm(a).split(), norm(b).split()
    if re.fullmatch(r"(\d+)/\d+", a) and s[0] == norm(b) or re.fullmatch(r"(\d+)/\d+", b) and t[0] == norm(a):
        return min(a, b, key=len)  # 5 and 5/5: the plain number can be counted
    if digits(a) and digits(a) == digits(b) and (set(s) <= set(t) or set(t) <= set(s)) and not {"not", "no", "under", "over", "about"} & (set(s) ^ set(t)):
        return max(a, b, key=len)  # 7.74 and CGPA 7.74
    return None


SHORT = re.compile(r"title|name|status|date|start|end|complet|kind|type|grade|score|mail|phone|link|url|price|amount|owner|number|code", re.I)
DAYS = set("monday tuesday wednesday thursday friday saturday sunday daily weekly monthly not no never only".split())


def together(key, a, b):
    """Two descriptions that add to each other, as one text. None when they may contradict each other."""
    s, t = norm(a).split(), norm(b).split()
    if SHORT.search(key) or max(len(s), len(t)) < 8 or min(len(s), len(t)) < 4:
        return None
    if f" {norm(b)} " in f" {norm(a)} ":
        return a
    if f" {norm(a)} " in f" {norm(b)} ":
        return b
    exact = lambda words, text: digits(text) | (set(words) & DAYS) | {w for w in words if w in MONTHS}
    x, y = exact(s, a), exact(t, b)
    if (x and y and x != y) or len(set(s) & set(t)) > .5 * min(len(set(s)), len(set(t))) or len(a) + len(b) > 1500:
        return None
    return f"{a} / {b}"


def combine(node, key, value, evidence):
    proof = node.setdefault("proof", {})  # where each detail came from, so a disagreement names the right source
    if key not in node["props"]:
        node["props"][key] = str(value)
        proof[key] = list(evidence or [])[:1]
        return
    old = node["props"][key]
    kept = agree(old, value)
    kept = together(key, old, str(value)) if kept is None else kept
    if kept is None:
        clash(node, key, old, value, evidence)
    elif kept != old:
        node["props"][key] = kept
        if kept == str(value).strip():
            proof[key] = list(evidence or [])[:1]


def clash(node, key, old, new, evidence):
    """Two sources disagree. Keep the first value, remember the other, and let the user decide."""
    seen = node.setdefault("conflicts", {}).setdefault(key, [{"value": str(old), "evidence": node.get("proof", {}).get(key) or node["evidence"][:1]}])
    if len(seen) < 6 and not any(agree(x["value"], new) for x in seen):
        seen.append({"value": str(new), "evidence": list(evidence or [])[:1]})


def you(op):
    return {"by": "you", "quote": op.get("note", ""), **{k: op[k] for k in ("source", "chunk") if op.get(k)}}


def add_evidence(item, more):
    for e in more or []:
        if e not in item["evidence"] and len(item["evidence"]) < 25:
            item["evidence"].append(e)


def replay(base, schema, edits):
    """Start from what the AI read and apply every correction in order."""
    g = Graph(schema)
    g.nodes = {k: copy_item(n) for k, n in base["nodes"].items()}
    g.edges = {k: copy_item(e) for k, e in base["edges"].items()}
    g.dropped, g.held = base.get("dropped", []), base.get("held", [])
    for edit in edits:
        if not edit.get("off"):
            g.skipped[edit.get("id")] = sum(not g.apply(op) for op in edit["ops"])
    return g


def copy_item(x):
    new = {**x, "evidence": list(x["evidence"])}
    if "props" in x:
        new["props"] = dict(x["props"])
    if "proof" in x:
        new["proof"] = dict(x["proof"])
    if "aliases" in x:
        new["aliases"] = list(x["aliases"])
    if "conflicts" in x:
        new["conflicts"] = {k: list(v) for k, v in x["conflicts"].items()}
    return new


def in_text(quote, text):
    """Is this quote really there? An ellipsis may stand for skipped words."""
    parts = [norm(x) for x in re.split(r"\.\.\.|…|\[|\]", quote)]
    parts = [x for x in parts if x]
    return bool(parts) and all(f" {x} " in text for x in parts)


def digits(text):
    return {x.lstrip("0") or "0" for x in re.findall(r"\d+", str(text))}


def assemble(sources, readings, mapping, schema, chunks_of, index=None):
    """Build the base graph from the AI's readings. Tables are filled in by code, row by row.

    A claim from text gets in only if its quote and its names are really in that piece of text."""
    g = Graph(schema)
    labels = {x["name"] for x in schema["labels"]}
    details = {x["name"]: {norm(d["name"]): d["name"] for d in x.get("properties", [])} for x in schema["labels"]}
    index = index or code_index(sources, mapping)
    for source in sources:
        if source["kind"] == "table":
            fill_table(g, source, mapping.get(source["id"]), index)
    for source in sources:
        for chunk in chunks_of(source):
            reading = readings.get(chunk["id"])
            if not reading:
                continue
            text, ids, unnamed = f" {norm(chunk['text'])} ", {}, {}
            words, numbers = set(text.split()), digits(chunk["text"])

            def hold(what, why, quote, op):
                g.held.append({"id": f"h{len(g.held)}", "text": what, "why": why, "quote": quote, "source": source["id"], "op": op})

            def proof(quote):
                return [{"source": source["id"], "chunk": chunk["id"], "quote": quote, "found": True}]

            for e in reading["entities"]:
                name = e["name"].strip()
                if e["label"] not in labels or not name:
                    continue
                props = {}
                for p in e["props"]:
                    key = details[e["label"]].get(norm(p["key"]), p["key"])
                    value = str(p["value"])
                    part = [w for w in norm(value).split() if w in words]
                    if digits(value) <= numbers and len(part) * 2 >= len(norm(value).split()):
                        props[key] = value
                    elif value.strip():
                        hold(f"{name}: {key} is {value}", "This detail isn't in the text.", e["quote"],
                             {"op": "set_props", "node": node_id(e["label"], name), "props": {key: value}})
                own = norm(name).split()
                known = node_id(e["label"], name) in g.nodes
                named = f" {norm(name)} " in text or all(w in words for w in own) or (known and any(w in words and len(w) > 2 for w in own))
                op = {"op": "add_node", "label": e["label"], "name": name, "props": props}
                if not named:
                    unnamed[norm(name)] = (e["label"], name)
                    hold(f"{name} ({e['label']})", "This name isn't in the text.", e["quote"], op)
                elif not in_text(e["quote"], text):
                    hold(f"{name} ({e['label']})", "The quote given for it isn't in the text.", e["quote"], op)
                else:
                    ids[norm(name)] = g.add_node(e["label"], name, props, proof(e["quote"]))
            for f in reading["facts"]:
                a, b, kind = ids.get(norm(f["from"])), ids.get(norm(f["to"])), rel_name(f["type"])
                who = unnamed.get(norm(f["from"])) or unnamed.get(norm(f["to"]))
                if who and bool(a) != bool(b) and in_text(f["quote"], text):
                    # "I know Python": the fact is there, but the page never says whose it is. Ask, once per page.
                    other, one = g.nodes[a or b]["label"], node_id(*who)
                    rules = {(r["from"], r["type"], r["to"]) for r in g.schema["relationships"]}
                    pair = [(who[0], one), (other, a or b)] if b else [(other, a or b), (who[0], one)]
                    if (pair[0][0], kind, pair[1][0]) not in rules:
                        pair.reverse()
                    if (pair[0][0], kind, pair[1][0]) in rules:
                        hold(f"{f['from']} {kind} {f['to']}", "The text never names " + who[1] + ".", f["quote"],
                             {"op": "add_edge", "from": pair[0][1], "type": kind, "to": pair[1][1], "note": f["quote"], "source": source["id"], "chunk": chunk["id"]})
                        g.held[-1]["who"] = who
                    continue
                if not a or not b or a == b:
                    continue
                way = g.fits(a, kind, b)
                if way == 0:
                    g.dropped.append({"text": f"{f['from']} {kind} {f['to']}", "quote": f["quote"],
                                      "from": g.nodes[a]["label"], "type": kind, "to": g.nodes[b]["label"], "a": a, "b": b})
                    continue
                if way == -1:
                    a, b = b, a
                if in_text(f["quote"], text):
                    g.add_edge(a, kind, b, proof(f["quote"]))
                else:
                    hold(f"{g.nodes[a]['name']} {kind} {g.nodes[b]['name']}", "The quote given for it isn't in the text.", f["quote"],
                         {"op": "add_edge", "from": a, "type": kind, "to": b})
    held = [h for h in g.held if not (h["op"]["op"] == "add_node" and node_id(h["op"]["label"], h["op"]["name"]) in g.nodes)]
    return {"nodes": g.nodes, "edges": g.edges, "dropped": g.dropped, "held": held}


def code_index(sources, mapping):
    """What every ID code stands for, across all tables, and which names belong to several codes."""
    name_of, codes = {}, {}
    for s in sources:
        for spec in (mapping.get(s["id"]) or {}).get("nodes", []):
            if not spec.get("id_column") or not spec.get("name_column"):
                continue
            for row in s.get("rows", []):
                code, name = row.get(spec["id_column"]), row.get(spec["name_column"])
                if code and name:
                    first = name_of.setdefault((spec["label"], code), name)
                    codes.setdefault((spec["label"], norm(first)), set()).add(code)
    return name_of, codes


def fill_table(g, source, plan, index):
    if not plan:
        return
    name_of, codes = index
    for number, row in enumerate(source["rows"], 2):  # row 1 is the header
        proof, made = [{"source": source["id"], "row": number}], {}
        for spec in plan["nodes"]:
            label = spec["label"]
            code = row.get(spec.get("id_column") or "", "")
            given = row.get(spec.get("name_column") or "", "")
            props = {p["key"]: row.get(p["column"], "") for p in spec["props"]}
            if code:
                # The code decides which thing this is. Two people called John Smith stay two people.
                name = name_of.get((label, code)) or given or f"{label} {code}"
                shared = len(codes.get((label, norm(name)), ())) > 1
                id = node_id(label, name) + (f" #{norm(code)}" if shared else "")
                if code != name:
                    props.setdefault("code", code)
                made[spec["key"]] = [g.add_node(label, name, props, proof, id=id)]
                if given and norm(given) != norm(name):
                    node = g.nodes[id]
                    node["aliases"] = list(dict.fromkeys(node.get("aliases", []) + [given]))[:8]
                continue
            names = [v.strip() for v in given.split(spec["split"])] if spec.get("split") else [given]
            made[spec["key"]] = [g.add_node(label, n, props, proof) for n in names if n]
        for link in plan["edges"]:
            for a in made.get(link["from"], []):
                for b in made.get(link["to"], []):
                    g.add_edge(a, rel_name(link["type"]), b, proof)


def lookalikes(g, limit=20):
    """Pairs of names that may be the same thing. The user decides.

    Only names that share a word shape are compared, so this stays quick on tens of thousands of things."""
    blocks, found, called = {}, {}, {}
    linked = {frozenset((r["from"], r["to"])) for r in g.schema["relationships"]}
    names = {i: norm(n["name"]) for i, n in g.nodes.items()}
    for i, n in g.nodes.items():
        name, label = names[i], n["label"]
        words = name.split()
        nums = tuple(re.findall(r"\d+", name))
        keys = {("same", name), (label, "compact", name.replace(" ", "")[:5])}
        for k, v in n["props"].items():
            if re.search(r"name|alias|called|known", k.lower()):
                called.setdefault((label, norm(v)), []).append(i)
        if len(words) > 1:
            keys.add((label, nums, "end", words[-1]))
        if len(name) > 3:
            keys |= {(label, nums, "head", name[:4]), (label, nums, "tail", name[-4:])}
        if len(words) > 1:
            keys |= {(label, "last", words[-1], words[0][0]), (label, "first", words[0], words[-1][0])}
        for k in keys:
            blocks.setdefault(k, []).append(i)
    # Things from one table with different codes are different by definition, so they are never compared.
    coded = {i for i, n in g.nodes.items() if n["props"].get("code")}
    for key, ids in blocks.items():
        if len(ids) < 2 or (key[0] != "same" and coded.issuperset(ids)):
            continue
        ids = sorted(ids, key=names.get)
        # In a crowded block, compare each name with its nearest neighbours in order.
        reach = len(ids) if len(ids) <= 60 else 12
        for k, a in enumerate(ids):
            for b in ids[k + 1 : k + 1 + reach]:
                x, y = g.nodes[a], g.nodes[b]
                if a in coded and b in coded and x["label"] == y["label"]:
                    continue
                pair = (a, b) if a < b else (b, a)
                if pair in found:
                    continue
                if frozenset(pair) in g.apart:
                    found[pair] = 0
                elif names[a] == names[b]:
                    # A project and its repository often share a name. If the plan connects the two kinds, that is no mistake.
                    found[pair] = 0.99 if x["label"] == y["label"] else 0 if frozenset((x["label"], y["label"])) in linked else 0.85
                else:
                    found[pair] = alike(x["name"], y["name"]) if x["label"] == y["label"] else 0
    for i, n in g.nodes.items():
        for other in called.get((n["label"], names[i]), ()):  # Sam, and someone whose short name is Sam
            pair = (i, other) if i < other else (other, i)
            if i != other and frozenset(pair) not in g.apart:
                found[pair] = 0.96
    best = sorted(((s, a, b) for (a, b), s in found.items() if s), reverse=True)[:limit]
    return [{"a": a, "b": b, "score": round(s, 2)} for s, a, b in best]


def alike(x, y):
    a, b = norm(x), norm(y)
    if re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return 0  # "Van 1" and "Van 2" are different things
    s, t = a.split(), b.split()
    if len(s) > 1 and len(t) > 1 and s[-1] == t[-1] and s[0][0] == t[0][0] and 1 in (len(s[0]), len(t[0])):
        return 0.95  # T. Reed, Tom Reed
    if len(s) > 1 and len(t) > 1 and s[0] == t[0] and s[-1][0] == t[-1][0] and 1 in (len(s[-1]), len(t[-1])):
        return 0.95  # Priya N., Priya Nair
    short, long = sorted((s, t), key=len)
    if short and len(short) < len(long) and long[: len(short)] == short and len(" ".join(short)) > 3:
        return 0.9  # Northgate, Northgate Mills
    c, d = sorted(("".join(s), "".join(t)), key=len)
    if len(c) > 4 and d.startswith(c):
        return 0.9 if c != d else 0.97  # P.R.I.S.M, PRISM
    if len(short) > 1 and len(short) < len(long) and long[-1] == short[-1]:
        rest = iter(long)
        if all(w in rest for w in short):
            return 0.88  # Reed Finch, Tom Reed Finch
    ratio = SequenceMatcher(None, a, b).ratio()
    return ratio if ratio >= 0.84 and min(len(a), len(b)) > 4 else 0


def describe(op, g):
    """One plain line for a correction, shown before the user accepts it."""
    def n(ref):
        id = g.find(ref)
        return g.nodes[id]["name"] if id else str(ref).split(":", 1)[-1]

    k = op["op"]
    if k == "add_node":
        return f"Add {op['name']} ({op['label']})"
    if k == "merge":
        return f"Merge {n(op['other'])} into {n(op['node'])}"
    if k == "rename":
        return f"Rename {n(op['node'])} to {op['name']}"
    if k == "retype":
        return f"Make {n(op['node'])} a {op['label']}"
    if k == "delete_node":
        return f"Delete {n(op['node'])}"
    if k == "set_props":
        return f"On {n(op['node'])}, set " + ", ".join(f"{a} to {b or 'nothing'}" for a, b in op["props"].items())
    if k == "keep_apart":
        return f"Keep {n(op['node'])} and {n(op['other'])} separate"
    if k == "allow_label":
        return f"Allow a new kind of thing: {op['label']}"
    if k == "allow_relationship":
        return f"Allow {op['from_label']} {rel_name(op['type'])} {op['to_label']}"
    if k.endswith("_where"):
        from .counts import say, select

        many = len(select(g, {"count": op["label"], "where": op["where"]})[0])
        which = f"every {op['label']} where {say(op['where'], op['label'])} ({many} now, and any added later)"
        if k == "delete_where":
            return f"Delete {which}"
        if k == "retype_where":
            return f"Make {which} a {op['new_label']}"
        return "Set " + ", ".join(f"{a} to {b}" for a, b in op["props"].items()) + f" on {which}"
    fact = f"{n(op['from'])} {rel_name(op['type'])} {n(op['to'])}"
    if k == "retype_edge":
        return f"Change “{fact}” to {rel_name(op['new_type'])}"
    if k == "move_edge":
        return f"Move “{fact}” to {n(op['new_from'])} {rel_name(op['type'])} {n(op['new_to'])}"
    return {"add_edge": "Add", "delete_edge": "Remove", "flip_edge": "Turn around"}[k] + f" “{fact}”"

"""Counting and filtering over the whole graph. The AI says what to count; this code does the counting.

If a request doesn't make sense (a detail that doesn't exist, two possible routes), it says so. It never guesses."""

import re
from collections import Counter
from datetime import date
from difflib import get_close_matches

from .graph import norm

TESTS = ["is", "is_not", "over", "under", "is_empty"]
UNITS = ["", "month", "year"]
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


class CantCount(Exception):
    """Said back to the AI (and logged) instead of returning a wrong number."""


# ---------- values ----------
def number(text):
    try:
        return float(re.sub(r"[,\s$€£₹%]", "", str(text)))
    except ValueError:
        return None


def day_first(values):
    """For dates like 03/04/2026: True or False if the column makes it clear, None if it can't be known."""
    pairs = [m.groups() for v in values if (m := re.match(r"\s*(\d{1,2})[/.-](\d{1,2})[/.-]\d{2,4}\b", str(v)))]
    if any(int(a) > 12 for a, _ in pairs):
        return True
    if any(int(b) > 12 for _, b in pairs):
        return False
    return None


def when(text, first=None):
    text = str(text).strip()
    try:
        if m := re.match(r"(\d{4})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?\b", text):
            return date(int(m[1]), int(m[2]), int(m[3] or 1))
        if m := re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b", text):
            a, b, y = int(m[1]), int(m[2]), int(m[3]) + (2000 if len(m[3]) == 2 else 0)
            if first is None and a != b and a <= 12 and b <= 12:
                return None
            day, month = (a, b) if (first or a > 12) else (b, a)
            return date(y, month, day)
        if m := re.match(r"(\d{1,2})(?:st|nd|rd|th)?[ -]([A-Za-z]{3})[a-z]*[ ,-]+(\d{4})", text):
            return date(int(m[3]), MONTHS[m[2].lower()], int(m[1]))
        if m := re.match(r"([A-Za-z]{3})[a-z]* (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})", text):
            return date(int(m[3]), MONTHS[m[1].lower()], int(m[2]))
    except (ValueError, KeyError):
        pass
    return None


# ---------- moving through the graph ----------
class Walker:
    def __init__(self, g):
        self.g, self.near, self.memo, self.byprop = g, {}, {}, {}
        self.triples = set()
        for e in g.edges.values():
            a, b = e["from"], e["to"]
            self.near.setdefault(a, []).append((e["type"], b))
            self.near.setdefault(b, []).append((e["type"], a))
            self.triples.add((g.nodes[a]["label"], e["type"], g.nodes[b]["label"]))
        self.labels = Counter(n["label"] for n in g.nodes.values())
        for n in g.nodes.values():
            for k, v in n["props"].items():
                self.byprop.setdefault((n["label"], norm(k)), (k, Counter()))[1][v] += 1

    def label(self, name):
        hit = next((x for x in self.labels if norm(x) == norm(name)), None)
        if not hit:
            raise CantCount(f"there is no kind of thing called {name}. Kinds: {', '.join(self.labels)}")
        return hit

    def prop(self, label, name):
        if not name or norm(name) == "name":
            return ""
        hit = self.byprop.get((label, norm(name)))
        if not hit:
            have = [k for (l, _), (k, _) in self.byprop.items() if l == label]
            raise CantCount(f"{label} has no detail called {name}. It has: {', '.join(have) or 'none'}")
        return hit[0]

    def route(self, start, target, via=()):
        """The connection types that lead from one kind to another. Refuses to choose between several."""
        found, layer = [], [((), start, (start,))]
        for _ in range(3):
            nxt = []
            for types, at, seen in layer:
                for a, t, b in self.triples:
                    for x, y in ((a, b), (b, a)):
                        if x == at and y not in seen:
                            step = (types + (t,), y, seen + (y,))
                            (found if y == target else nxt).append(step)
            layer = nxt
        routes = sorted({f[0] + ("|",) + f[2] for f in found}, key=len)
        plain = lambda r: r[: r.index("|")]
        via = tuple(re.sub(r"\W+", "_", v.strip()).upper() for v in via or () if v.strip())
        if via:
            routes = [r for r in routes if plain(r) == via]
            if not routes:
                raise CantCount(f"{' then '.join(via)} doesn't lead from {start} to {target}")
        if not routes:
            raise CantCount(f"nothing connects {start} to {target}")
        if len(routes) > 1:
            tell = "; ".join(f"via {list(plain(r))} through {' > '.join(r[r.index('|') + 1:])}" for r in routes[:5])
            raise CantCount(f"there are several routes from {start} to {target}. Say which with via: {tell}")
        r = routes[0]
        return plain(r), r[r.index("|") + 2 :]

    def reach(self, start, route):
        key = (start, route)
        if key not in self.memo:
            layer = [start]
            for kind, label in zip(*route):
                layer = list(dict.fromkeys(b for a in layer for t, b in self.near.get(a, ()) if t == kind and self.g.nodes[b]["label"] == label))
            self.memo[key] = layer
        return self.memo[key]


def field(walker, start, spec):
    """Turns {label, via, prop} into a function: thing -> [(value, id of the thing that has it)]."""
    g = walker.g
    label = walker.label(spec["label"]) if spec.get("label") else start
    prop = walker.prop(label, spec.get("prop"))
    route = None if label == start and not spec.get("via") else walker.route(start, label, spec.get("via"))

    def get(id):
        at = [id] if route is None else walker.reach(id, route)
        out = [(g.nodes[i]["props"].get(prop) if prop else g.nodes[i]["name"], i) for i in at]
        return [(v, i) for v, i in out if v not in (None, "")]

    values = list(walker.byprop[(label, norm(prop))][1]) if prop else [n["name"] for n in g.nodes.values() if n["label"] == label]
    return get, label, prop, values


def tester(walker, start, test):
    get, label, prop, values = field(walker, start, test)
    kind, want, title = test["test"], str(test.get("value", "")), f"{label}.{prop or 'name'}"
    if kind == "is_empty":
        return lambda id: not get(id)
    if kind in ("is", "is_not"):
        if not any(norm(v) == norm(want) for v in values):
            close = get_close_matches(norm(want), {norm(v) for v in values}, 4, 0.5)
            show = [v for v in values if norm(v) in close] or values[:6]
            raise CantCount(f"no {title} is '{want}'. Closest: {', '.join(str(v)[:40] for v in show[:6])}")
        if kind == "is":
            return lambda id: any(norm(v) == norm(want) for v, _ in get(id))
        return lambda id: all(norm(v) != norm(want) for v, _ in get(id))
    first = day_first([*values, want])
    for read in (number, lambda v: when(v, first)):
        limit = read(want)
        good = sum(read(v) is not None for v in values)
        if limit is not None and good:
            if good < len(values) * 0.9:
                raise CantCount(f"only {good} of {len(values)} values of {title} can be compared with '{want}'")
            over = kind == "over"
            return lambda id: any((x > limit if over else x < limit) for v, _ in get(id) if (x := read(v)) is not None)
    hint = " Dates like 03/04/2026 could be read two ways." if first is None and any(re.match(r"\d{1,2}/\d{1,2}/", str(v)) for v in values) else ""
    raise CantCount(f"{title} can't be compared with '{want}'.{hint}")


def select(g, spec, walker=None):
    """The things that match. Returns (ids, error)."""
    walker = walker or Walker(g)
    try:
        label = walker.label(spec["count"])
        tests = [tester(walker, label, t) for t in spec["where"]]
    except CantCount as error:
        return [], str(error)
    return [i for i, n in g.nodes.items() if n["label"] == label and all(t(i) for t in tests)], ""


def say(tests, label):
    word = {"is": "is", "is_not": "is not", "over": "is over", "under": "is under", "is_empty": "is empty"}
    return " and ".join(f"{'' if not t.get('label') or t['label'] == label else t['label'] + ' '}{t.get('prop') or 'name'} {word[t['test']]} {t.get('value', '')}".strip() + (f" (reached through {' then '.join(t['via'])})" if len(t.get('via') or ()) > 1 else "") for t in tests)


def count(g, spec, walker=None, top=15):
    """Returns {"text", "about", "error"}: the result as text, and the ids it is about."""
    walker = walker or Walker(g)
    try:
        return _count(g, spec, walker, top)
    except CantCount as error:
        return {"text": "", "about": [], "error": str(error)}


def _count(g, spec, walker, top):
    label = walker.label(spec["count"])
    ids = [i for i, n in g.nodes.items() if n["label"] == label]
    tests = [tester(walker, label, t) for t in spec["where"]]
    groups = []
    for group in spec["group_by"][:2]:
        get, _, prop, values = field(walker, label, group)
        unit = group.get("unit") or ""
        if unit:
            first = day_first(values)
            if sum(when(v, first) is not None for v in values) < len(values) * 0.9:
                raise CantCount(f"{group.get('label') or label}.{prop or 'name'} isn't a clear date")
            cut = 7 if unit == "month" else 4
            groups.append(lambda id, get=get, first=first, cut=cut: [(d.isoformat()[:cut], None) for v, _ in get(id) if (d := when(v, first))])
        else:
            # A shared name is shown with its code, so two different things stay apart.
            groups.append(lambda id, get=get, prop=prop: [(v, i if not prop else None) for v, i in get(id)])
    adds = walker.prop(label, spec["number"]) if spec.get("number") else ""
    hits, everyone, sums, about, unread, matched = Counter(), Counter(), {}, {}, 0, 0
    for id in ids:
        good = all(t(id) for t in tests)
        matched += good
        keys = [()]
        for get in groups:
            options = list(dict.fromkeys(get(id))) or [("(none)", None)]
            keys = [k + (o,) for k in keys for o in options]
        value = number(g.nodes[id]["props"].get(adds, "")) if adds and good else None
        unread += bool(adds and good and value is None)
        for key in set(keys):
            everyone[key] += 1
            if good:
                hits[key] += 1
                about[key] = [i for _, i in key if i and i != id]
                if value is not None:
                    sums.setdefault(key, []).append(value)
    share = lambda a, b: f"{a} of {b} ({a / b:.1%})" if b else "0"
    lines = [f"{label} things" + (f" where {say(spec['where'], label)}: {share(matched, len(ids))}" if tests else f": {len(ids)}")]
    amount = lambda v: f"{adds} total {_num(sum(v))}, average {_num(sum(v) / len(v))}, lowest {_num(min(v))}, highest {_num(max(v))}"
    if groups:
        order = sorted(hits, key=lambda k: (-(sum(sums.get(k, [])) if adds else hits[k]), str(k)))
        shown = lambda v, i: str(v) + (f" ({g.nodes[i]['props']['code']})" if i and g.nodes[i]["props"].get("code") else "")
        for key in order[:top]:
            line = f"  {' + '.join(shown(*x) for x in key)}: " + (share(hits[key], everyone[key]) if tests else str(hits[key]))
            lines.append(line + (f"; {amount(sums[key])}" if sums.get(key) else ""))
        if len(order) > top:
            lines.append(f"  and {len(order) - top} more groups, " + ("all with a smaller total" if adds else f"none with more than {hits[order[top]]}"))
        missing = sum(1 for k in everyone if any(v == "(none)" for v, _ in k))
        if missing and tests:
            lines.append("  (none) means the graph has no such connection or value for them")
        if len(everyone) > len(hits):
            lines.append(f"  {len(everyone) - len(hits)} groups have none")
    elif sums:
        lines.append("  " + amount(sums[()]))
    if unread:
        lines.append(f"  {unread} of them have no readable {adds} and are left out of the total")
    order = sorted(about, key=lambda k: -hits[k])
    return {"text": "\n".join(lines), "about": list(dict.fromkeys(i for k in order[:8] for i in about[k])), "error": ""}


def _num(x):
    return f"{round(x, 2):,.2f}".rstrip("0").rstrip(".")


def fields(g, walker=None):
    """Each kind's details with their most common values, so the AI can name them exactly."""
    walker = walker or Walker(g)
    lines = [f"- {label}: {many} things" for label, many in walker.labels.items()]
    for (label, _), (key, values) in walker.byprop.items():
        some = ", ".join(str(v)[:40] for v, _ in values.most_common(6))
        lines.append(f"- {label}.{key}: on {sum(values.values())} of {walker.labels[label]}, {len(values)} different values, e.g. {some}")
    lines += [f"- connection: {a} {t} {b}" for a, t, b in sorted(walker.triples)]
    return "\n".join(lines)

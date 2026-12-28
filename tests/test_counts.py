from builder import counts as C
from builder import graph as G

SCHEMA = {"labels": [{"name": n} for n in ("Order", "Customer", "City", "Store")], "relationships": []}


def make(two_routes=False):
    g = G.Graph(SCHEMA)
    add = lambda label, name, **props: g.add_node(label, name, props, [])
    leeds, york = add("City", "Leeds"), add("City", "York")
    ann, bob = add("Customer", "Ann", code="C1"), add("Customer", "Bob", code="C2")
    shop = add("Store", "North")
    g.add_edge(ann, "LIVES_IN", leeds), g.add_edge(bob, "LIVES_IN", york)
    if two_routes:
        g.add_edge(shop, "IS_IN", york)
    for i, (who, status, price, day) in enumerate([(ann, "Returned", "10", "2026-01-05"), (ann, "ok", "5", "2026-01-20"), (bob, "returned", "1,000", "2026-02-01"), (ann, "returned", "2", "2026-02-03")]):
        o = add("Order", f"O{i}", status=status, price=price, day=day)
        g.add_edge(who, "PLACED", o), g.add_edge(o, "FROM", shop)
    return g


def spec(where=(), group_by=(), number=""):
    return {"count": "Order", "where": list(where), "group_by": [{"label": l, "prop": p, **(x[0] if x else {})} for l, p, *x in group_by], "number": number}


RETURNED = {"label": "Order", "prop": "status", "test": "is", "value": "returned"}


def test_counts_and_shares():
    r = C.count(make(), spec([RETURNED], [("Customer", "")]))
    assert "3 of 4 (75.0%)" in r["text"] and "Ann (C1): 2 of 3" in r["text"] and "Bob (C2): 1 of 1" in r["text"]
    assert r["about"] == ["customer:ann", "customer:bob"]


def test_two_steps_away():
    text = C.count(make(), spec([RETURNED], [("City", "")]))["text"]
    assert "Leeds: 2 of 3" in text and "York: 1 of 1" in text


def test_two_routes_are_refused_until_one_is_named():
    g = make(two_routes=True)
    assert "several routes" in C.count(g, spec([RETURNED], [("City", "")]))["error"]
    text = C.count(g, spec([RETURNED], [("City", "", {"via": ["PLACED", "LIVES_IN"]})]))["text"]
    assert "Leeds: 2 of 3" in text and "York: 1 of 1" in text


def test_a_wrong_request_never_returns_a_number():
    g = make()
    bad = lambda **k: C.count(g, spec([{**RETURNED, **k}]))
    assert "no detail called colour" in bad(prop="colour")["error"]
    assert "Closest: Returned" in bad(value="return")["error"]
    assert bad(value="return", test="is_not")["error"]
    assert bad(test="over", value="5")["error"]
    assert C.count(g, {**spec(), "count": "Ghost"})["error"]


def test_numbers_and_dates():
    g = make()
    text = C.count(g, spec([], [("Customer", "")], "price"))["text"]
    assert text.index("Bob") < text.index("Ann") and "total 1,000" in text and "total 17" in text
    over = lambda prop, value: C.count(g, spec([{"label": "", "prop": prop, "test": "over", "value": value}]))["text"]
    assert "2 of 4" in over("price", "5") and "2 of 4" in over("day", "2026-01-31")
    text = C.count(g, spec([], [("", "day", {"unit": "month"})]))["text"]
    assert "2026-01: 2" in text and "2026-02: 2" in text


def test_unclear_dates_are_refused():
    assert C.when("03/04/2026") is None and C.when("03/04/2026", True).month == 4
    assert C.day_first(["03/04/2026", "25/04/2026"]) is True and C.day_first(["03/04/2026"]) is None


def test_change_everything_that_matches_now_and_later():
    op = {"op": "delete_where", "label": "Order", "where": [RETURNED]}
    g = make()
    assert g.apply(op) and sum(n["label"] == "Order" for n in g.nodes.values()) == 1
    assert "where status is returned (3 now" in G.describe(op, make())
    assert not make().apply({**op, "where": [{**RETURNED, "value": "lost"}]})

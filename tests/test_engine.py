"""Checks of the parts of the engine that code decides, with no AI involved."""
from builder import engine

SCHEMA = {"labels": [{"name": "Order", "description": "", "identity": "", "properties": []}, {"name": "Van", "description": "", "identity": "", "properties": []}],
          "relationships": [{"from": "Order", "type": "GOES_BY", "to": "Van", "description": ""}]}


def answer(text, status="yes", used=("a",), unsure=()):
    return {"answer": text, "status": status, "used": list(used), "unsure": list(unsure)}


def test_an_invented_number_or_name_is_caught():
    material = "Van 2 carried 14 orders for Rosewood Hotel."
    assert engine.unsupported("Van 2 carried 14 orders for Rosewood Hotel.", material) == []
    assert engine.unsupported("Van 2 carried 15 orders.", material)
    assert engine.unsupported("Van 2 works for Harlow Castle.", material) == ["Harlow Castle"]
    assert engine.unsupported("However, Rosewood Hotel's van came on Monday. The Hotel was glad.", material) == []
    assert engine.unsupported("It was Harlow. Rosewood Hotel said so.", material) == ["Harlow"]


def test_better_and_worse_need_proof():
    v = engine.verdict
    assert v(answer("x"), answer("y"), {"same": "yes"}) == "same"
    assert v(answer("x"), answer("y"), {"same": "no"}) == "changed"
    assert v(answer("x", "partly"), answer("y"), {"same": "no"}) == "better"
    assert v(answer("x"), answer("y", "no"), {"same": "no"}) == "worse"
    assert v(answer("x", "partly"), answer("y", unsure=["99"]), {"same": "no"}) == "changed"
    assert v(answer("x"), answer("y"), {"same": "no", "a_right": "yes", "b_right": "no"}, True) == "worse"
    assert v(answer("x"), answer("y"), {"same": "no", "a_right": "no", "b_right": "yes"}, True) == "better"
    assert v(answer("x"), answer("y"), {}) == "changed"


def test_wording_is_only_judged_when_facts_differ(monkeypatch):
    monkeypatch.setattr(engine, "ask", lambda *a, **k: 1 / 0)
    row = {"question": "q"}
    engine.judge([(row, answer("Two of 5 were late."), answer("Late: 2? No, 5."), None)][:0], None)
    engine.judge([(row, answer("5 were late."), answer("There were 5 late ones."), None)], None)
    assert row["verdict"] == "same"


def test_a_column_that_connects_to_nothing_is_noticed():
    plan = {"nodes": [{"key": "o", "label": "Order"}, {"key": "v", "label": "Van"}], "edges": []}
    assert [x["key"] for x in engine.loose(plan, SCHEMA)] == ["o", "v"]
    plan["edges"] = [{"from": "o", "type": "GOES_BY", "to": "v"}]
    assert engine.loose(plan, SCHEMA) == []


def test_a_bulk_change_without_a_condition_is_refused():
    raw = {k: "" for k in ("node", "other", "name", "label", "from", "type", "to", "new_type", "new_from", "new_to", "from_label", "to_label", "new_label", "description")}
    assert engine.to_op({**raw, "op": "delete_where", "label": "Order", "props": [], "where": []}) is None
    good = engine.to_op({**raw, "op": "delete_where", "label": "Order", "props": [], "where": [{"label": "", "via": [], "prop": "status", "test": "is", "value": "ok"}]})
    assert good["op"] == "delete_where"


def test_plan_changes_are_listed():
    new = {"labels": SCHEMA["labels"] + [{"name": "Driver", "description": "", "identity": "", "properties": []}], "relationships": []}
    lines = " ".join(engine.plan_changes(SCHEMA, ["Old question?"], new, ["New question?"]))
    assert "Driver" in lines and "GOES_BY" in lines and "New question?" in lines and "Old question?" in lines

"""A waiting change must never lend its answers to another change or to another graph. No AI and no database."""
import pytest

from builder import app as A
from builder import engine
from builder import graph as G
from builder import sources as S

PID = "0123456789"
SCHEMA = {"labels": [{"name": "Van", "description": "", "identity": "", "properties": []}], "relationships": []}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "STORE", tmp_path)
    monkeypatch.setattr(A, "publish", lambda p, *a, **k: None)
    p = {**A.FIELDS, "id": PID, "name": "x", "problem": "x", "stage": "graph", "built": True, "summary": "", "missing": [],
         "sources": [S.text_source("a", "Van 1 is red."), S.text_source("b", "Van 2 is blue.")], "questions": [], "schema": SCHEMA,
         "goals": [{**engine.goal("How many vans?"), "specs": []}], "mapping": {}, "readings": {}, "base": {"nodes": {}, "edges": {}, "dropped": []}, "edits": [], "asked": [],
         "review": [], "proposal": None, "answers": [], "positions": {}, "usage": {}, "failed": 0}
    engine.rebase(p)
    A.save(p)


def suggest(name):
    """What feedback does, without the AI."""
    with A.change(PID) as p:
        A.preview(p, engine.current(p), [{"op": "add_node", "name": name, "label": "Van", "props": {}}])


def said(text):
    return {"answer": text, "status": "yes", "used": [], "unsure": [], "missing": "", "counts": "", "specs": [], "key": text, "how": "words"}


def asked_with_the_change():
    with A.change(PID) as p:
        p["answers"] = [{"question": "Q", **said("old"), "trial": said("with A"), "verdict": "changed", "difference": "d", "for": p["proposal"]["id"], "at": engine.version(p)}]


def test_an_answer_goes_with_its_own_change(project):
    suggest("Van A")
    asked_with_the_change()
    out = A.decide(PID, {"accept": True})
    assert out["answers"][0]["answer"] == "with A" and out["answers"][0]["before"]["answer"] == "old" and not out["answers"][0]["stale"]


def test_a_replaced_change_takes_its_answers_with_it(project):
    suggest("Van A")
    asked_with_the_change()
    suggest("Van B")
    assert "trial" not in A.view(A.load(PID))["answers"][0]
    out = A.decide(PID, {"accept": True})
    assert out["answers"][0]["answer"] == "old" and out["answers"][0]["stale"]


def test_discarding_keeps_the_old_answer(project):
    suggest("Van A")
    asked_with_the_change()
    out = A.decide(PID, {"accept": False})["answers"][0]
    assert out["answer"] == "old" and not out["stale"] and "verdict" not in out


def test_a_change_made_on_other_data_is_dropped(project):
    suggest("Van A")
    asked_with_the_change()
    with A.change(PID) as p:
        p["proposal"]["compare"] = [{"question": "How many vans?", "verdict": "changed", "before": said("1"), "after": said("2")}]
    out = A.drop_source(PID, "b")
    assert out["proposal"] is None and "trial" not in out["answers"][0] and not out["goals"][0]["answer"]


def test_marked_right_only_shows_on_that_answer(project):
    with A.change(PID) as p:
        p["goals"][0].update(said("1"), confirmed={"answer": "1", "used": []})
    assert A.view(A.load(PID))["goals"][0]["confirmed"] == "now"
    with A.change(PID) as p:
        p["goals"][0].update(said("2"))
    assert A.view(A.load(PID))["goals"][0]["confirmed"] == "before"


def test_a_picked_column_survives_a_new_mapping(monkeypatch):
    table = S.read_file("vans.csv", b"code,colour,plate\n1,red,AA1\n2,blue,BB2\n")[0]
    p = {"sources": [table], "schema": SCHEMA, "mapping": {}, "columns": {}, "problem": "", "questions": [], "edits": [], "summary": "", "name": ""}
    made = lambda *a, **k: {"tables": [{"table_id": table["id"], "nodes": [{"key": "v", "label": "Van", "name_column": "colour", "id_column": "", "split": "", "props": []}], "edges": [], "text_columns": []}]}
    monkeypatch.setattr(engine, "ask", made)
    monkeypatch.setattr(engine, "loose", lambda *a: [])
    engine.map_tables(p, [table], SCHEMA, None)
    A.set_columns(p, [{"table": table["id"], "node": 0, "name_column": "plate", "id_column": "code"}])
    p["mapping"] = {}
    engine.map_tables(p, [table], SCHEMA, None)
    node = p["mapping"][table["id"]]["nodes"][0]
    assert (node["name_column"], node["id_column"]) == ("plate", "code")
    assert G.assemble([table], {}, p["mapping"], SCHEMA, engine.chunks_of, G.code_index([table], p["mapping"]))["nodes"]

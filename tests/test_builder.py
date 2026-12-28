"""Checks that need no AI and no database.  Run:  uv run --with pytest python -m pytest tests"""

import io

from builder import graph as G
from builder import sources as S

SCHEMA = {"labels": [{"name": n} for n in ("Person", "Place", "Company")], "relationships": [
    {"from": "Person", "type": "WORKS_AT", "to": "Company"}, {"from": "Company", "type": "IS_IN", "to": "Place"}]}


def reading(entities, facts=()):
    return {"entities": [{"name": n, "label": l, "props": [], "quote": q} for n, l, q in entities],
            "facts": [{"from": a, "type": t, "to": b, "quote": q} for a, t, b, q in facts]}


def base(*texts_and_readings):
    sources = [S.text_source(f"s{i}", t) for i, (t, _) in enumerate(texts_and_readings)]
    chunks = lambda s: S.chunk_text(s["text"])
    readings = {chunks(s)[0]["id"]: r for s, (_, r) in zip(sources, texts_and_readings)}
    return G.assemble(sources, readings, {}, SCHEMA, chunks)


ONE = ("Tom Reed works at Acme.", reading([("Tom Reed", "Person", "Tom Reed works"), ("Acme", "Company", "at Acme")], [("Acme", "WORKS_AT", "Tom Reed", "works at Acme"), ("Acme", "IS_IN", "Tom Reed", "works at Acme")]))
TWO = ("T. Reed left. Acme is in Oslo.", reading([("T. Reed", "Person", "T. Reed left"), ("Acme", "Company", "Acme"), ("Oslo", "Place", "Oslo")], [("Acme", "IS_IN", "Oslo", "Acme is in Oslo")]))


def test_direction_schema_and_quotes():
    b = base(ONE)
    assert list(b["edges"]) == ["person:tom reed|WORKS_AT|company:acme"]  # turned the right way round
    assert len(b["dropped"]) == 1  # a company can't be in a person
    assert b["nodes"]["person:tom reed"]["evidence"][0]["found"]


def test_claims_the_text_does_not_back_up_are_held_back():
    text = "Tom Reed has worked at Acme since 2019."
    r = reading([("Tom Reed", "Person", "Tom Reed has worked"), ("Acme", "Company", "at Acme"), ("Zed", "Company", "at Acme"), ("Reed", "Person", "made up words")],
                [("Tom Reed", "WORKS_AT", "Acme", "Tom Reed owns Acme")])
    r["entities"][0]["props"] = [{"key": "since", "value": "2019"}, {"key": "salary", "value": "90000"}]
    b = base((text, r))
    assert set(b["nodes"]) == {"person:tom reed", "company:acme"} and not b["edges"]
    assert b["nodes"]["person:tom reed"]["props"] == {"since": "2019"}
    assert len(b["held"]) == 4
    g = G.replay(b, SCHEMA, [{"id": "e", "ops": [b["held"][-1]["op"]]}])  # the user says it is true after all
    assert "person:tom reed|WORKS_AT|company:acme" in g.edges


def test_same_name_different_codes_stay_apart():
    people = S.read_file("people.csv", b"id,name,town\n1,John Smith,Leeds\n2,John Smith,York\n3,Ada,Hull\n")[0]
    visits = S.read_file("visits.csv", b"person,place\n1,Oslo\n2,Rome\n2,Paris\n")[0]
    spec = lambda key, label, name="", code="", props=(): {"key": key, "label": label, "name_column": name, "id_column": code, "split": "", "props": [{"key": k, "column": k} for k in props]}
    plan = {people["id"]: {"nodes": [spec("p", "Person", "name", "id", ["town"])], "edges": []},
            visits["id"]: {"nodes": [spec("p", "Person", code="person"), spec("t", "Place", "place")], "edges": [{"from": "p", "type": "VISITED", "to": "t"}]}}
    b = G.assemble([people, visits], {}, plan, SCHEMA, lambda s: [])
    smiths = [n for n in b["nodes"].values() if n["name"] == "John Smith"]
    assert sorted((n["props"]["code"], n["props"]["town"]) for n in smiths) == [("1", "Leeds"), ("2", "York")]
    assert sum(e["from"] == "person:john smith #2" for e in b["edges"].values()) == 2
    assert not G.lookalikes(G.replay(b, SCHEMA, []))


def test_sources_that_disagree_are_reported():
    t = S.read_file("t.csv", b"name,stock\nBolt,5\nBolt,5.0\nBolt,9\n")[0]
    plan = {t["id"]: {"nodes": [{"key": "a", "label": "Place", "name_column": "name", "id_column": "", "split": "", "props": [{"key": "stock", "column": "stock"}]}], "edges": []}}
    b = G.assemble([t], {}, plan, SCHEMA, lambda s: [])
    assert [x["value"] for x in b["nodes"]["place:bolt"]["conflicts"]["stock"]] == ["5", "9"]
    g = G.replay(b, SCHEMA, [{"id": "e", "ops": [{"op": "set_props", "node": "place:bolt", "props": {"stock": "9"}}]}])
    assert g.nodes["place:bolt"]["props"]["stock"] == "9" and not g.nodes["place:bolt"]["conflicts"]


def test_corrections_survive_new_data():
    edits = [{"id": "e1", "ops": [{"op": "merge", "node": "person:tom reed", "other": "person:t reed"}, {"op": "rename", "node": "company:acme", "name": "Acme Ltd"}]}]
    g = G.replay(base(ONE, TWO), SCHEMA, edits)
    assert g.nodes["person:tom reed"]["aliases"] == ["T. Reed"] and g.nodes["company:acme"]["name"] == "Acme Ltd"
    g = G.replay(base(ONE), SCHEMA, edits)  # the second source was removed
    assert g.skipped == {"e1": 1} and g.nodes["company:acme"]["name"] == "Acme Ltd"


def test_undo_restores_everything():
    b = base(ONE, TWO)
    before = G.replay(b, SCHEMA, [])
    G.replay(b, SCHEMA, [{"ops": [{"op": "delete_node", "node": "company:acme"}, {"op": "retype", "node": "place:oslo", "label": "City"}]}])
    after = G.replay(b, SCHEMA, [])
    assert before.nodes == after.nodes and before.edges == after.edges and before.schema == after.schema


def test_edge_corrections():
    g = G.replay(base(ONE, TWO), SCHEMA, [])
    e = {"from": "person:tom reed", "type": "WORKS_AT", "to": "company:acme"}
    assert g.apply({"op": "flip_edge", **e}) and "company:acme|WORKS_AT|person:tom reed" in g.edges
    assert not g.apply({"op": "delete_edge", **e})
    assert g.apply({"op": "add_edge", "from": "person:t reed", "type": "lives in", "to": "place:oslo"})
    assert "person:t reed|LIVES_IN|place:oslo" in g.edges


def test_lookalikes():
    for a, b in [("T. Reed", "Tom Reed"), ("Priya N.", "Priya Nair"), ("Northgate Mill", "Northgate Mills"), ("Acme", "Acme Ltd")]:
        assert G.alike(a, b), (a, b)
    for a, b in [("Van 1", "Van 2"), ("Order 1041", "Order 1042"), ("Ada Finch", "Tom Reed"), ("Oslo", "Rome")]:
        assert not G.alike(a, b), (a, b)
    g = G.replay(base(ONE, TWO), SCHEMA, [{"ops": [{"op": "keep_apart", "node": "person:tom reed", "other": "person:t reed"}]}])
    assert not G.lookalikes(g)


def test_tables_join_on_codes():
    people = S.read_file("people.csv", b"id,name,firm\n7,Ada,Acme\n8,Bo,Acme; Zed\n")[0]
    visits = S.read_file("visits.csv", b"person,city\n7,Oslo\n9,Rome\n")[0]
    spec = lambda key, label, name="", code="", split="": {"key": key, "label": label, "name_column": name, "id_column": code, "split": split, "props": []}
    plan = {people["id"]: {"nodes": [spec("p", "Person", "name", "id"), spec("c", "Company", "firm", split=";")], "edges": [{"from": "p", "type": "WORKS_AT", "to": "c"}]},
            visits["id"]: {"nodes": [spec("p", "Person", code="person"), spec("t", "Place", "city")], "edges": []}}
    b = G.assemble([people, visits], {}, plan, SCHEMA, lambda s: [])
    assert {"person:ada", "person:bo", "person:person 9", "company:zed"} <= set(b["nodes"]) and "person:7" not in b["nodes"]
    assert len(b["edges"]) == 3 and len(b["nodes"]["person:ada"]["evidence"]) == 2


def test_reading_files():
    zoe, koln = "Zo" + chr(235), "K" + chr(246) + "ln"
    assert S.read_file("a.json", b'[{"x": 1, "y": ["a", "b"]}]')[0]["rows"] == [{"x": "1", "y": "a; b"}]
    assert S.read_file("a.csv", f"naam;stad\n{zoe};{koln}\n".encode("cp1252"))[0]["rows"][0]["naam"] == zoe
    assert S.read_paste("a\tb\n1\t2\n3\t4")[0]["kind"] == "table"
    assert S.read_paste("Hello, there.\nThis is, in short, text.")[0]["kind"] == "text"
    from docx import Document
    from openpyxl import Workbook

    book, raw = Workbook(), io.BytesIO()
    book.active.append(["name", "n"]), book.active.append(["Ada", 3]), book.save(raw)
    assert S.read_file("b.xlsx", raw.getvalue())[0]["rows"] == [{"name": "Ada", "n": "3"}]
    doc, raw = Document(), io.BytesIO()
    doc.add_paragraph("Ada was here."), doc.save(raw)
    assert S.read_file("c.docx", raw.getvalue())[0]["text"] == "Ada was here."


def test_chunks_lose_nothing():
    text = "\n\n".join(f"Paragraph {i}. " + "Some words here. " * (i * 9) for i in range(40)) + "x" * 9000
    chunks = [c["text"] for c in S.chunk_text(text)]
    assert max(map(len, chunks)) <= S.CHUNK_SIZE
    squash = lambda t: "".join(t.split())
    assert squash("".join(chunks)) == squash(text)

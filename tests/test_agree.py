"""Values that say the same in other words are not conflicts, and likely duplicates are offered."""

from builder import graph as G


def test_agree():
    for a, b, kept in [("Sep 2021", "September 2021", "Sep 2021"), ("2018", "June 2018", "June 2018"), ("Oct 2026", "2026-10-06", "2026-10-06"),
                       ("5", "5/5", "5"), ("7.74", "CGPA 7.74", "CGPA 7.74"), ("a.dev", "https://a.dev/", "https://a.dev/")]:
        assert G.agree(a, b) == kept, (a, b)
    for a, b in [("2025-02-14", "January 2025"), ("5", "9"), ("done", "not done"), ("5 days", "5 weeks"), ("4/5", "5"), ("Software Developer", "Software Engineer"), ("June 2025", "July 2025")]:
        assert G.agree(a, b) is None, (a, b)


def test_two_descriptions_are_both_kept():
    g = G.Graph({"labels": [], "relationships": []})
    one, two = "A workspace for research teams with shared documents and chat", "Finds papers and answers questions with sources for students"
    i = g.add_node("Project", "Flow", {"description": one})
    g.add_node("Project", "Flow", {"description": two})
    g.add_node("Project", "Flow", {"description": one})
    assert g.nodes[i]["props"]["description"] == f"{one} / {two}" and "conflicts" not in g.nodes[i]


def test_merge_keeps_earlier_conflicts():
    g = G.Graph({"labels": [], "relationships": []})
    a, b = g.add_node("P", "One", {"n": "1"}), g.add_node("P", "Two", {"n": "2"})
    g.add_node("P", "Two", {"n": "3"})
    g.merge(a, b)
    assert [x["value"] for x in g.nodes[a]["conflicts"]["n"]] == ["1", "2", "3"]


def test_duplicate_hints():
    for a, b in [("P.R.I.S.M", "PRISM"), ("ThesisFlow", "Thesis Flow AI"), ("Ada Finch", "Mary Ada Finch"), ("21st.dev catalog", "21st.dev Component Catalog")]:
        assert G.alike(a, b), (a, b)
    g = G.Graph({"labels": [], "relationships": [{"from": "Project", "type": "HAS_CODE_IN", "to": "Repo"}]})
    g.add_node("Project", "Flow"), g.add_node("Repo", "Flow")
    assert not G.lookalikes(g)
    g.add_node("Person", "Ada Finch", {"short name": "Addy"}), g.add_node("Person", "Addy")
    assert len(G.lookalikes(g)) == 1


def test_facts_on_a_page_that_never_names_the_person_are_asked_about():
    from builder import engine as E
    from builder import sources as S
    schema = {"labels": [{"name": "Person"}, {"name": "Topic"}], "relationships": [{"from": "Person", "type": "KNOWS", "to": "Topic"}]}
    pages = [S.text_source("a", "Ada Finch wrote this."), S.text_source("b", "I know Python and SQL.")]
    ent = lambda n, l, q: {"name": n, "label": l, "props": [], "quote": q}
    fact = lambda t, q: {"from": "Ada Finch", "type": "KNOWS", "to": t, "quote": q}
    chunks = lambda s: S.chunk_text(s["text"])
    readings = {chunks(pages[0])[0]["id"]: {"entities": [ent("Ada Finch", "Person", "Ada Finch wrote")], "facts": []},
                chunks(pages[1])[0]["id"]: {"entities": [ent("Ada Finch", "Person", "I know"), ent("Python", "Topic", "Python"), ent("SQL", "Topic", "SQL")],
                                            "facts": [fact("Python", "I know Python"), fact("SQL", "and SQL"), fact("SQL", "invented words")]}}
    base = G.assemble(pages, readings, {}, schema, chunks)
    assert not base["edges"]  # nothing is added without asking
    p = {"sources": pages, "dismissed": []}
    ask = [f for f in E.findings(p, G.replay(base, schema, [])) if f["id"].startswith("whose")]
    assert len(ask) == 1 and len(ask[0]["choices"][0]["ops"]) == 2
    g = G.replay(base, schema, [{"id": "e", "ops": ask[0]["choices"][0]["ops"]}])
    assert "person:ada finch|KNOWS|topic:python" in g.edges and g.edges["person:ada finch|KNOWS|topic:python"]["evidence"][0]["source"] == pages[1]["id"]
    assert not [f for f in E.findings(p, g) if f["id"].startswith("whose")]


def test_a_disagreement_names_the_source_of_each_value():
    g = G.Graph({"labels": [], "relationships": []})
    row, one, two = {"source": "t", "row": 3}, {"source": "a", "chunk": "1"}, {"source": "b", "chunk": "2"}
    i = g.add_node("P", "Flow", {"score": "4"}, [row])
    g.add_node("P", "Flow", {"stage": "live"}, [one])
    g.add_node("P", "Flow", {"stage": "paused"}, [two])
    assert [x["evidence"] for x in g.nodes[i]["conflicts"]["stage"]] == [[one], [two]]


def test_long_values_that_may_contradict_are_not_joined():
    assert G.together("details", "Delivers bread every Monday to the shops in town", "Brings fresh loaves on Friday for all our customers there") is None
    assert G.together("notes", "Reached 98 percent accuracy on the first test set", "The model was correct in 91 of all cases overall") is None
    assert G.together("title", "Bachelor of Technology in Computer Science and Engineering", "B Tech with a focus on data and learning systems") is None

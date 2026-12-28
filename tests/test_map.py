"""What the map asks for: everything of a kind, branches, and ways to group them."""
import pytest

from builder import app as A
from builder import graph as G


@pytest.fixture
def small(monkeypatch):
    g = G.Graph({"labels": [], "relationships": []})
    for op in (
        [{"op": "add_node", "label": "Course", "name": f"Course {i}", "props": {"kind": "Work" if i < 2 else "Online"}} for i in range(6)]
        + [{"op": "add_node", "label": "School", "name": n} for n in ("Oak", "Elm")]
        + [{"op": "add_node", "label": "Tool", "name": n} for n in ("Git", "GitHub", "Loom")]
        + [{"op": "add_edge", "from": f"course:course {i}", "type": "FROM", "to": "school:oak" if i < 3 else "school:elm"} for i in range(6)]
        + [{"op": "add_edge", "from": f"course:course {i}", "type": "COVERS", "to": f"tool:{t}"} for i in (0, 1) for t in ("git", "github")]
        + [{"op": "add_edge", "from": "course:course 2", "type": "COVERS", "to": "tool:loom"}]
    ):
        assert g.apply(op)
    monkeypatch.setattr(A, "load", lambda pid: {"built": True, "sources": []})
    monkeypatch.setattr(A.engine, "current", lambda p: g)
    return g


def test_a_kind_brings_every_member(small):
    r = A.see("p", {"kind": "Course"})
    assert r["place"]["total"] == 6
    assert len([n for n in r["nodes"] if n["label"] == "Course"]) == 6


def test_a_kind_can_be_grouped_by_what_it_connects_to(small):
    ties = A.see("p", {"kind": "Course"})["place"]["ties"]
    assert set(ties) == {"School"}  # tools don't reach most courses
    assert ties["School"]["course:course 0"] == "Oak" and len(ties["School"]) == 6


def test_a_thing_shows_its_branches(small):
    place = A.see("p", {"around": "course:course 0"})["place"]
    assert {(b["type"], b["total"]) for b in place["groups"]} == {("FROM", 1), ("COVERS", 2)}


def test_used_together_needs_more_than_one_shared_thing(small):
    assert [(x["id"], x["shared"]) for x in A.see("p", {"around": "tool:git"})["place"]["beside"]] == [("tool:github", 2)]
    assert A.see("p", {"around": "tool:loom"})["place"]["beside"] == []


def test_groups_offer_their_values(small):
    assert A.choices(small) == {"Course": {"kind": ["Online", "Work"]}}

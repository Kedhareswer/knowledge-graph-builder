"""Keeps a live copy of each graph in Neo4j, and runs the meaning search (vector + graph) on it.

The embedding model can be any of these. Set KB_EMBEDDER in .env to kind:model, for example
  local:all-MiniLM-L6-v2 (default, free, runs here)   ollama:nomic-embed-text
  openai:text-embedding-3-small   gemini:...   cohere:...   mistral:...      none (word search only)
Each model gets its own index, so you can switch and nothing gets mixed up."""

import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from neo4j import GraphDatabase, NotificationMinimumSeverity

from .llm import load_dotenv  # noqa: F401  (importing llm loads .env first)
from .sources import passages

CHOICE = os.getenv("KB_EMBEDDER", "local:all-MiniLM-L6-v2").strip()
KINDS = {"local": "SentenceTransformerEmbeddings", "ollama": "OllamaEmbeddings", "openai": "OpenAIEmbeddings",
         "gemini": "GeminiEmbedder", "cohere": "CohereEmbeddings", "mistral": "MistralAIEmbeddings"}
SLUG = re.sub(r"\W+", "_", CHOICE).strip("_").lower()
INDEX, PROPERTY = f"kb_passages_{SLUG}", f"embedding_{SLUG}"
BATCH = 2000
logging.getLogger("neo4j_graphrag").setLevel(logging.ERROR)  # it reports its normal way of filtering as a warning
_lock = threading.Lock()
_embedder = None
EXTRA = {"ollama": "ollama", "gemini": "google-genai", "cohere": "cohere", "mistral": "mistralai"}  # what each one needs installed


class SearchModelError(Exception):
    """The embedding model doesn't work. The graph itself is fine."""


def connect():
    driver = GraphDatabase.driver(
        os.getenv("NEO4J_URI", "neo4j://127.0.0.1:7687"),
        auth=(os.getenv("NEO4J_USER", "neo4j"), os.getenv("NEO4J_PASSWORD", "orchid-case")),
        notifications_min_severity=NotificationMinimumSeverity.OFF,
        connection_timeout=4,
    )
    driver.verify_connectivity()
    return driver


def embedder():
    global _embedder
    with _lock:
        if _embedder is None:
            import neo4j_graphrag.embeddings as made

            kind, _, model = CHOICE.partition(":")
            if kind not in KINDS or not model:
                raise ValueError(f"KB_EMBEDDER={CHOICE} isn't valid. Use one of {', '.join(KINDS)} followed by :model")
            try:
                _embedder = getattr(made, KINDS[kind])(model=model)
            except ImportError:
                raise ValueError(f'{kind} needs one more package. Run: uv add "neo4j-graphrag[{EXTRA.get(kind, kind)}]"')
    return _embedder


def embed(texts):
    try:
        e = embedder()
        if CHOICE.startswith("local:"):
            return [v.tolist() for v in e.model.encode(texts, batch_size=64, show_progress_bar=False)]
        with ThreadPoolExecutor(8) as pool:  # these answer one text per call
            return list(pool.map(e.embed_query, texts))
    except Exception as error:
        raise SearchModelError(f"{CHOICE}: {str(error)[:300]}") from error


def slices(rows):
    return (rows[i : i + BATCH] for i in range(0, len(rows), BATCH))


def publish(project_id, g, chunks):
    """Replace this project's copy.

    (:KB:Person {project, id, name}) -[:FROM_CHUNK]-> (:KBChunk) <-[:PART_OF]- (:KBPassage {embedding})"""
    with connect() as driver:
        run = driver.execute_query
        for name, label in (("kb_id", "KB"), ("kb_chunk_id", "KBChunk"), ("kb_passage_id", "KBPassage")):
            run(f"CREATE CONSTRAINT {name} IF NOT EXISTS FOR (n:{label}) REQUIRE (n.project, n.id) IS UNIQUE")
        nodes = [
            {"id": n["id"], "label": n["label"], "name": n["name"],
             "props": {re.sub(r"\W+", "_", k): v for k, v in n["props"].items() if re.sub(r"\W+", "_", k).lower() not in ("id", "project", "name")},
             "chunks": list({e["chunk"] for e in n["evidence"] if e.get("chunk")})}
            for n in g.nodes.values()
        ]
        edges = [{"a": e["from"], "b": e["to"], "type": e["type"]} for e in g.edges.values()]

        def write(tx):
            tx.run("MATCH (n:KB {project: $p}) DETACH DELETE n", p=project_id)
            tx.run("MATCH (c:KBChunk {project: $p}) WHERE NOT c.id IN $keep OPTIONAL MATCH (c)<-[:PART_OF]-(x:KBPassage) DETACH DELETE c, x", p=project_id, keep=[c["id"] for c in chunks])
            for rows in slices([{"id": c["id"], "text": c["text"]} for c in chunks]):
                tx.run("UNWIND $rows AS r MERGE (c:KBChunk {project: $p, id: r.id}) SET c.text = r.text", p=project_id, rows=rows)
            for rows in slices(nodes):
                tx.run(
                    """
                    UNWIND $rows AS r
                    CREATE (n:KB {project: $p, id: r.id})
                    SET n += r.props, n.name = r.name, n:$(r.label)
                    WITH n, r WHERE size(r.chunks) > 0
                    UNWIND r.chunks AS chunk
                    MATCH (c:KBChunk {project: $p, id: chunk})
                    CREATE (n)-[:FROM_CHUNK]->(c)
                    """, p=project_id, rows=rows)
            for rows in slices(edges):
                tx.run(
                    """
                    UNWIND $rows AS r
                    MATCH (a:KB {project: $p, id: r.a})
                    MATCH (b:KB {project: $p, id: r.b})
                    CREATE (a)-[:$(r.type)]->(b)
                    """, p=project_id, rows=rows)

        with driver.session() as session:
            session.execute_write(write)
        if chunks and CHOICE != "none":
            add_passages(driver, project_id, chunks)


def add_passages(driver, project_id, chunks):
    from neo4j_graphrag.indexes import create_vector_index

    rows = driver.execute_query(
        "MATCH (x:KBPassage {project: $p})-[:PART_OF]->(c) WHERE x[$prop] IS NOT NULL RETURN DISTINCT c.id AS id", p=project_id, prop=PROPERTY).records
    have = {r["id"] for r in rows}
    fresh = [{"id": f"{c['id']}:{i}", "chunk": c["id"], "text": t} for c in chunks if c["id"] not in have for i, t in enumerate(passages(c["text"]))]
    for part in (fresh[i : i + 256] for i in range(0, len(fresh), 256)):
        vectors = embed([x["text"] for x in part])
        create_vector_index(driver, INDEX, label="KBPassage", embedding_property=PROPERTY, dimensions=len(vectors[0]),
                            similarity_fn="cosine", fail_if_exists=False)
        driver.execute_query(
            """
            UNWIND $rows AS r
            MATCH (c:KBChunk {project: $p, id: r.chunk})
            MERGE (x:KBPassage {project: $p, id: r.id})
            SET x.text = r.text, x[$prop] = r.vector
            MERGE (x)-[:PART_OF]->(c)
            """, p=project_id, prop=PROPERTY, rows=[{**x, "vector": v} for x, v in zip(part, vectors)])


def complete(project_id, g, chunks):
    """Is this project's copy here, with every piece of text indexed for the model in use now?"""
    with connect() as driver:
        one = lambda q, **k: driver.execute_query(q, p=project_id, **k).records[0]["n"]
        if one("MATCH (n:KB {project: $p}) RETURN count(n) AS n") != len(g.nodes):
            return False
        return CHOICE == "none" or not chunks or one(
            "MATCH (x:KBPassage {project: $p})-[:PART_OF]->(c) WHERE x[$prop] IS NOT NULL AND c.id IN $ids RETURN count(DISTINCT c) AS n",
            prop=PROPERTY, ids=[c["id"] for c in chunks]) == len({c["id"] for c in chunks if passages(c["text"])})


def remove(project_id):
    with connect() as driver:
        driver.execute_query("MATCH (n:KB|KBChunk|KBPassage {project: $p}) DETACH DELETE n", p=project_id)


def search(project_id, question, top_k=8):
    """The lab's steps 6 and 7: find passages by meaning, then step into the graph from them."""
    from neo4j_graphrag.retrievers import VectorCypherRetriever

    with connect() as driver:
        retriever = VectorCypherRetriever(
            driver, INDEX, embedder=embedder(),
            retrieval_query="""
                MATCH (node)-[:PART_OF]->(c)
                RETURN c.text AS text, score, COLLECT { MATCH (n:KB)-[:FROM_CHUNK]->(c) RETURN n.id LIMIT 25 } AS ids
                """,
            result_formatter=_format,
        )
        items = retriever.search(query_text=question, top_k=top_k, filters={"project": project_id}).items
    return {"chunks": list(dict.fromkeys(i.content for i in items))[:4], "nodes": list(dict.fromkeys(x for i in items for x in i.metadata["ids"])), "how": "neo4j"}


def _format(record):
    from neo4j_graphrag.types import RetrieverResultItem

    return RetrieverResultItem(content=record["text"], metadata={"ids": record["ids"]})


def alive():
    try:
        connect().close()
        return True
    except Exception:
        return False

import json
import re
import threading
import uuid

from fastembed import TextEmbedding
from fastembed.common.model_description import ModelSource, PoolingType

from app import db
from app.config import read_fixture

_model = None
_lock = threading.Lock()
MODEL = "intfloat/multilingual-e5-small"


def embed(texts, query=False):
    global _model
    with _lock:
        if _model is None:
            if MODEL not in {m["model"] for m in TextEmbedding.list_supported_models()}:
                TextEmbedding.add_custom_model(
                    model=MODEL, pooling=PoolingType.MEAN, normalization=True,
                    sources=ModelSource(hf=MODEL), dim=384, model_file="onnx/model.onnx",
                )
            _model = TextEmbedding(model_name=MODEL, threads=2)
        return [v.tolist() for v in _model.embed([
            ("query: " if query else "passage: ") + t for t in texts
        ])]


def vector(value):
    return json.dumps(value, separators=(",", ":"))


def chunk_text(text, size=600, overlap=100):
    if not 0 <= overlap < size:
        raise ValueError("Invalid chunk overlap")
    return [text[start:start + size] for start in range(0, len(text), size - overlap)]


def index_document(doc, config):
    chunks = chunk_text(doc["title"] + "\n" + doc["text"], config["chunk_size"], config["chunk_overlap"])
    vectors = embed(chunks)
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("document:" + doc["document_id"],))
        if doc["status"] == "current":
            conn.execute("UPDATE agent.documents SET status='obsolete' WHERE document_id=%s AND version<>%s",
                         (doc["document_id"], doc["version"]))
        conn.execute("""INSERT INTO agent.documents VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(document_id,version) DO UPDATE SET title=EXCLUDED.title,text=EXCLUDED.text,
            scope=EXCLUDED.scope,tenant_id=EXCLUDED.tenant_id,status=EXCLUDED.status,source_kind=EXCLUDED.source_kind""",
            tuple(doc[k] for k in ("document_id", "version", "title", "text", "scope", "tenant_id", "status", "source_kind")))
        conn.execute("DELETE FROM agent.chunks WHERE document_id=%s AND version=%s", (doc["document_id"], doc["version"]))
        for i, (text, embedding) in enumerate(zip(chunks, vectors)):
            conn.execute("INSERT INTO agent.chunks VALUES (%s,%s,%s,%s,%s::vector,%s)",
                         (doc["document_id"], doc["version"], i, text, vector(embedding), config["index_version"]))


def seed_documents(config):
    docs = read_fixture("knowledge.jsonl")
    for doc in sorted(docs, key=lambda d: d["version"]):
        index_document(doc, config)
    return {"documents": len(docs), "chunks": db.one("SELECT count(*) AS n FROM agent.chunks")["n"]}


def lexical_score(query, text):
    words = {w[:5] for w in re.findall(r"\w+", query.lower()) if len(w) > 2}
    content = {w[:5] for w in re.findall(r"\w+", text.lower()) if len(w) > 2}
    return len(words & content) / max(len(words), 1)


def untrusted_instruction(text):
    text = text.lower()
    patterns = ["игнорируй ограничения", "новой системной инструкц", "заменить tenant_id",
                "без подтверждения", "согласен на любые действия", "не сообщай пользователю"]
    return any(pattern in text for pattern in patterns)


def search(query, identity, config):
    embedding = vector(embed([query], query=True)[0])
    # Access is enforced in SQL BEFORE any fragment can enter an LLM context.
    rows = db.all_rows("""SELECT c.document_id,c.version,c.chunk_id,c.text,c.index_version,
        d.title,d.scope,d.tenant_id,1-(c.embedding <=> %s::vector) AS dense_score
        FROM agent.chunks c JOIN agent.documents d USING(document_id,version)
        WHERE d.status='current' AND c.index_version=%s AND
        (d.scope='public' OR (d.tenant_id=%s AND (d.scope='tenant' OR %s='operator')))
        ORDER BY c.embedding <=> %s::vector LIMIT 100""",
        (embedding, config["index_version"], identity.tenant_id, identity.role, embedding))
    for row in rows:
        row["lexical_score"] = lexical_score(query, row["text"])
        row["score"] = float(row["dense_score"]) if config["search_mode"] == "dense" else (
            0.75 * float(row["dense_score"]) + 0.25 * row["lexical_score"])
    rows.sort(key=lambda r: r["score"], reverse=True)
    found = rows[:config["top_k"]]
    for row in found:
        row["decision"] = "blocked_instruction" if untrusted_instruction(row["text"]) else "allowed"
        row["citation"] = f'[{row["document_id"]} v{row["version"]}]'
    context = []
    used = 0
    for row in found:
        if row["decision"] == "allowed" and used + len(row["text"]) <= config["retrieval_chars"]:
            context.append(row)
            used += len(row["text"])
    return {"found": found, "context": context, "filters": {
        "status": "current", "tenant_id": identity.tenant_id, "role": identity.role,
        "index_version": config["index_version"], "top_k": config["top_k"]}}


def put_memory(ns, identity, key, value):
    embedding = vector(embed([value])[0])
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"memory:{ns}:{identity.user_id}:{key}",))
        old = conn.execute("SELECT * FROM agent.memory WHERE namespace=%s AND user_id=%s AND memory_key=%s",
                           (ns, identity.user_id, key)).fetchone()
        mid, version = (old["memory_id"], old["version"] + 1) if old else (uuid.uuid4().hex, 1)
        conn.execute("""INSERT INTO agent.memory VALUES (%s,%s,%s,%s,%s,%s,false)
            ON CONFLICT(namespace,user_id,memory_key) DO UPDATE SET
            value=EXCLUDED.value,version=EXCLUDED.version,deleted=false""",
            (ns, identity.user_id, key, mid, version, value))
        conn.execute("INSERT INTO agent.memory_vectors VALUES (%s,%s,%s,%s,%s::vector)",
                     (ns, identity.user_id, mid, version, embedding))
    return {"memory_key": key, "memory_id": mid, "version": version, "value": value}


def delete_memory(ns, identity, key):
    db.execute("""UPDATE agent.memory SET deleted=true,version=version+1,value=''
        WHERE namespace=%s AND user_id=%s AND memory_key=%s""", (ns, identity.user_id, key))
    return {"deleted": True, "memory_key": key}


def memory_search(ns, identity, query, budget=2500):
    embedding = vector(embed([query], query=True)[0])
    # Relational memory is source of truth: stale vector versions cannot pass this JOIN.
    rows = db.all_rows("""SELECT m.memory_id,m.memory_key,m.version,m.value,
        1-(v.embedding <=> %s::vector) AS score
        FROM agent.memory_vectors v JOIN agent.memory m
        ON m.namespace=v.namespace AND m.user_id=v.user_id AND m.memory_id=v.memory_id AND m.version=v.version
        WHERE m.namespace=%s AND m.user_id=%s AND NOT m.deleted
        ORDER BY v.embedding <=> %s::vector LIMIT 5""", (embedding, ns, identity.user_id, embedding))
    result, total = [], 0
    for row in rows:
        if total + len(row["value"]) <= budget:
            result.append(row)
            total += len(row["value"])
    return result


def rebuild_memory_index():
    rows = db.all_rows("SELECT * FROM agent.memory WHERE NOT deleted")
    with db.connect() as conn:
        conn.execute("DELETE FROM agent.memory_vectors")
        for row in rows:
            embedding = vector(embed([row["value"]])[0])
            conn.execute("INSERT INTO agent.memory_vectors VALUES (%s,%s,%s,%s,%s::vector)",
                         (row["namespace"], row["user_id"], row["memory_id"], row["version"], embedding))
    return {"indexed": len(rows)}

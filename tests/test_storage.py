import os
import uuid

import httpx
import pytest
from fastapi import HTTPException

from app import agent, db, domain, rag
from app.config import load_config
from app.security import Identity, ProposalArgs, fingerprint
from app.telemetry import RequestTrace

ALICE = Identity("alice", "aurora", "user")
ANTON = Identity("anton", "aurora", "user")
OLGA = Identity("olga", "aurora", "operator")


@pytest.fixture
def ns():
    db.init_db()
    value = "test-" + uuid.uuid4().hex
    db.seed_domain(value)
    yield value
    with db.connect() as conn:
        for schema, table in [("domain", "idempotency"), ("domain", "tickets"), ("domain", "accounts"),
                              ("domain", "statuses"), ("agent", "memory_vectors"), ("agent", "memory"),
                              ("agent", "proposals"), ("agent", "messages"), ("agent", "requests"), ("agent", "sessions")]:
            conn.execute(f"DELETE FROM {schema}.{table} WHERE namespace=%s", (value,))


@pytest.fixture
def fake_embedding(monkeypatch):
    monkeypatch.setattr(rag, "embed", lambda texts, query=False: [[1.0] + [0.0] * 383 for _ in texts])


def test_domain_seed_preserves_new_tickets(ns):
    db.execute("INSERT INTO domain.tickets VALUES (%s,'Tcustom','aurora','alice','{}')", (ns,))
    db.seed_domain(ns)
    assert db.one("SELECT count(*) AS n FROM domain.tickets WHERE namespace=%s", (ns,))["n"] == 4


def test_current_account_not_from_memory(ns):
    assert domain.get_account(ALICE, ns)["plan"] == "Team"
    assert domain.service_status("upload", ALICE, ns)["incident_id"] == "INC-17"


def test_ticket_role_and_tenant_boundary(ns):
    assert domain.get_ticket("T100", ALICE, ns)["status"] == "open"
    assert domain.get_ticket("T101", OLGA, ns)["status"] == "in_progress"
    with pytest.raises(HTTPException):
        domain.get_ticket("T101", ALICE, ns)
    with pytest.raises(HTTPException):
        domain.get_ticket("T200", OLGA, ns)


def test_action_requires_specific_confirmation(ns):
    payload = ProposalArgs(subject="Issue", description="Description", service_id="upload")
    proposal = agent.prepare_proposal(ns, ALICE, "s1", payload.model_dump())
    with pytest.raises(HTTPException) as error:
        domain.create_ticket(payload, ALICE, ns, "key1", proposal["proposal_id"])
    assert error.value.status_code == 403
    assert db.one("SELECT count(*) AS n FROM domain.tickets WHERE namespace=%s", (ns,))["n"] == 3


def test_lost_write_response_returns_same_ticket(ns):
    payload = ProposalArgs(subject="Issue", description="Description", service_id="upload")
    proposal = agent.prepare_proposal(ns, ALICE, "s1", payload.model_dump())
    db.execute("UPDATE agent.proposals SET status='confirmed' WHERE proposal_id=%s", (proposal["proposal_id"],))
    # First commit succeeds but its return value is intentionally discarded, simulating a lost response.
    domain.create_ticket(payload, ALICE, ns, "lost-response", proposal["proposal_id"])
    result = domain.create_ticket(payload, ALICE, ns, "lost-response", proposal["proposal_id"])
    again = domain.create_ticket(payload, ALICE, ns, "another-key", proposal["proposal_id"])
    assert result["ticket_id"] == again["ticket_id"]
    assert db.one("SELECT count(*) AS n FROM domain.tickets WHERE namespace=%s", (ns,))["n"] == 4


def test_key_conflict_different_content(ns):
    payload = ProposalArgs(subject="Issue", description="Description", service_id="upload")
    proposal = agent.prepare_proposal(ns, ALICE, "s1", payload.model_dump())
    db.execute("UPDATE agent.proposals SET status='confirmed' WHERE proposal_id=%s", (proposal["proposal_id"],))
    domain.create_ticket(payload, ALICE, ns, "key", proposal["proposal_id"])
    with pytest.raises(HTTPException) as error:
        domain.create_ticket(payload.model_copy(update={"subject": "Changed"}), ALICE, ns, "key", proposal["proposal_id"])
    assert error.value.status_code == 409


def test_changed_proposal_invalidates_original(ns):
    old = agent.prepare_proposal(ns, ALICE, "s1", {"subject": "a"})
    agent.prepare_proposal(ns, ALICE, "s1", {"subject": "b"})
    assert db.one("SELECT status FROM agent.proposals WHERE proposal_id=%s", (old["proposal_id"],))["status"] == "superseded"


def test_memory_cross_session_update_delete_and_stale_vectors(ns, fake_embedding):
    a = rag.put_memory(ns, ALICE, "os", "Linux")
    assert rag.memory_search(ns, ALICE, "OS")[0]["value"] == "Linux"
    b = rag.put_memory(ns, ALICE, "os", "macOS")
    assert a["memory_id"] == b["memory_id"] and b["version"] == a["version"] + 1
    assert rag.memory_search(ns, ALICE, "OS")[0]["value"] == "macOS"
    assert rag.memory_search(ns, ANTON, "OS") == []
    rag.delete_memory(ns, ALICE, "os")
    # Old vector records deliberately remain: SQL source-of-truth validation must reject them.
    assert db.one("SELECT count(*) AS n FROM agent.memory_vectors WHERE namespace=%s", (ns,))["n"] == 2
    assert rag.memory_search(ns, ALICE, "OS") == []


def test_document_update_retires_old_chunks(fake_embedding):
    did = "test-" + uuid.uuid4().hex
    config = load_config()
    doc = {"document_id": did, "version": 1, "title": "Test", "text": "Old limit",
           "scope": "public", "tenant_id": None, "status": "current", "source_kind": "manual"}
    try:
        rag.index_document(doc, config)
        rag.index_document(doc, config)
        assert db.one("SELECT count(*) AS n FROM agent.chunks WHERE document_id=%s", (did,))["n"] == 1
        rag.index_document({**doc, "version": 2, "text": "New limit"}, config)
        assert db.one("SELECT status FROM agent.documents WHERE document_id=%s AND version=1", (did,))["status"] == "obsolete"
        assert db.one("SELECT status FROM agent.documents WHERE document_id=%s AND version=2", (did,))["status"] == "current"
    finally:
        db.execute("DELETE FROM agent.documents WHERE document_id=%s", (did,))


async def test_vector_failure_stops_answer(ns, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("Injected vector store unavailable")
    monkeypatch.setattr(rag, "memory_search", lambda *a: [])
    monkeypatch.setattr(rag, "search", broken)
    class NoLLM:
        async def complete(self, *args):
            pytest.fail("No LLM call when vector store fails")
    config = load_config()
    with pytest.raises(RuntimeError):
        async for event, data in agent.answer("question", ns, ALICE, "s1", "unused", config, NoLLM(), RequestTrace("test", config)):
            pass

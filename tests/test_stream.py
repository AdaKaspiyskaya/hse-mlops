import json
import os
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import agent, api, db, rag
from app.config import load_config
from app.security import Identity, fingerprint
from app.telemetry import RequestTrace

ALICE = Identity("alice", "aurora", "user")


class FakeLLM:
    calls = 0

    async def complete(self, *args):
        self.calls += 1
        return '{"tools":[]}'

    async def stream(self, *args):
        self.calls += 1
        yield "Первый "
        yield "второй"


@pytest.fixture
def context(monkeypatch):
    ns = "test-" + uuid.uuid4().hex
    db.init_db()
    db.seed_domain(ns)
    monkeypatch.setattr(rag, "memory_search", lambda *a: [])
    monkeypatch.setattr(rag, "search", lambda *a: {"found":[],"context":[],"filters":{}})
    state = SimpleNamespace(llm=FakeLLM(), inflight=0)
    class Request:
        app = SimpleNamespace(state=state)

        async def is_disconnected(self):
            return False
    yield ns, Request(), state
    with db.connect() as conn:
        for schema, table in [("domain","idempotency"),("domain","tickets"),("domain","accounts"),("domain","statuses"),
                              ("agent","proposals"),("agent","messages"),("agent","requests"),("agent","sessions")]:
            conn.execute(f"DELETE FROM {schema}.{table} WHERE namespace=%s", (ns,))


async def call(context, key="key", text="Вопрос"):
    ns, request, state = context
    return await api.chat(api.Chat(session_id="s1", message=text), request, ALICE, ns, "Bearer unused", key)


async def consume(response):
    return "".join([part async for part in response.body_iterator])


async def test_success_and_request_idempotency(context):
    first = await consume(await call(context))
    ns, _, state = context
    assert '"state": "completed"' in first
    assert state.llm.calls == 2
    assert db.one("SELECT count(*) AS n FROM agent.messages WHERE namespace=%s", (ns,))["n"] == 2
    replay = await consume(await call(context))
    assert '"replayed": true' in replay
    assert state.llm.calls == 2


async def test_same_key_other_content_conflict(context):
    await consume(await call(context))
    with pytest.raises(HTTPException) as exc:
        await call(context, text="Другой вопрос")
    assert exc.value.status_code == 409


async def test_parallel_same_session_conflict(context):
    first = await call(context)
    with pytest.raises(HTTPException) as exc:
        await call(context, key="second")
    assert exc.value.status_code == 409
    await consume(first)
    assert context[2].inflight == 0


async def test_cancel_does_not_save_partial_answer(context):
    response = await call(context)
    iterator = response.body_iterator
    async for part in iterator:
        if part.startswith("event: text"):
            break
    await iterator.aclose()
    ns, _, state = context
    assert state.inflight == 0
    assert db.one("SELECT state FROM agent.requests WHERE namespace=%s", (ns,))["state"] == "cancelled"
    assert db.one("SELECT count(*) AS n FROM agent.messages WHERE namespace=%s", (ns,))["n"] == 0
    # Lock released: next request with a fresh key can run.
    assert '"state": "completed"' in await consume(await call(context, key="next"))


async def test_vector_failure_saved_as_failure(context, monkeypatch):
    def broken(*a):
        raise RuntimeError("Injected vector outage")
    monkeypatch.setattr(rag, "search", broken)
    result = await consume(await call(context))
    ns, _, state = context
    assert 'event: error' in result
    assert db.one("SELECT state FROM agent.requests WHERE namespace=%s", (ns,))["state"] == "failed"
    assert state.llm.calls == 0


async def test_real_http_lost_response_recovery(context):
    ns, _, _ = context
    payload = {"subject":"Test lost response","description":"Controlled test","service_id":"upload","priority":"P3"}
    proposal = agent.prepare_proposal(ns, ALICE, "s1", payload)
    tr = RequestTrace("controlled-fault-" + uuid.uuid4().hex, load_config())
    with tr.span("confirmation"):
        result = await agent.confirm(proposal["proposal_id"], "lost-http", ns, ALICE,
            os.environ["TOKEN_ALICE"], fingerprint(payload), "lost_write_response_once", tr)
    again = await agent.confirm(proposal["proposal_id"], "lost-http", ns, ALICE,
                               os.environ["TOKEN_ALICE"], fingerprint(payload))
    assert result["ticket_id"] == again["ticket_id"]
    assert db.one("SELECT count(*) AS n FROM domain.tickets WHERE namespace=%s", (ns,))["n"] == 4
    assert any(e["stage"] == "lost_response_retry" for e in tr.data["events"])

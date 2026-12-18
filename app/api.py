import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager

import httpx
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import Field
from psycopg.types.json import Jsonb

from app import agent, db, rag
from app.config import load_config
from app.llm import LLM, ModelLimit
from app.security import StrictModel, authenticate, fingerprint, namespace, require_admin
from app.telemetry import RequestTrace, configure


@asynccontextmanager
async def lifespan(app):
    db.init_db()
    db.execute("UPDATE agent.requests SET state='failed' WHERE state='running'")
    configure()
    app.state.llm = LLM()
    app.state.inflight = 0
    yield


app = FastAPI(title="NimbusDesk support agent", version="1.0.0", lifespan=lifespan)


class Chat(StrictModel):
    session_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    message: str = Field(min_length=1, max_length=4000)
    config: str | None = Field(default=None, pattern=r"^(baseline|candidate)$")


class Memory(StrictModel):
    value: str = Field(min_length=1, max_length=1000)


class Confirmation(StrictModel):
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


def sse(event, data):
    return "event: " + event + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"


@app.get("/health/live")
def live():
    return {"status": "running"}


@app.get("/health")
async def health(request: Request):
    try:
        db.one("SELECT 1 AS ok")
        database = "healthy"
    except Exception:
        database = "unavailable"
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            domain = (await client.get(os.environ["DOMAIN_URL"] + "/health")).status_code == 200
    except Exception:
        domain = False
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            tracing = (await client.get(os.getenv("JAEGER_URL", "http://jaeger:16686") + "/api/services")).status_code == 200
    except Exception:
        tracing = False
    vector_ok = db.one("SELECT count(*) AS n FROM pg_extension WHERE extname='vector'")["n"] == 1 if database == "healthy" else False
    return {"database": database, "vector_store": "healthy" if vector_ok else "unavailable",
            "domain": "healthy" if domain else "unavailable", "tracing": "healthy" if tracing else "unavailable",
            "documents": db.one("SELECT count(*) AS n FROM agent.chunks")["n"] if vector_ok else 0,
            "llm": await request.app.state.llm.health()}


@app.post("/admin/seed", dependencies=[Depends(require_admin)])
async def seed(ns=Depends(namespace)):
    domain = await asyncio.to_thread(db.seed_domain, ns)
    documents = await asyncio.to_thread(rag.seed_documents, load_config())
    return {**domain, **documents}


@app.post("/admin/rebuild-memory", dependencies=[Depends(require_admin)])
def rebuild():
    return rag.rebuild_memory_index()


@app.post("/admin/restart", dependencies=[Depends(require_admin)])
async def restart():
    if db.one("SELECT count(*) AS n FROM agent.requests WHERE state='running'")["n"]:
        raise HTTPException(409, "Wait until active requests finish before restarting")
    async def exit_after_response():
        await asyncio.sleep(0.5)
        os._exit(0)
    asyncio.create_task(exit_after_response())
    return {"restarting": True, "persistence": "PostgreSQL and vector volumes are retained"}


@app.post("/chat")
async def chat(body: Chat, request: Request, identity=Depends(authenticate), ns=Depends(namespace),
               authorization: str = Header(), idempotency_key: str = Header(min_length=1, max_length=200)):
    config = load_config(body.config)
    key_hash = fingerprint(body.model_dump())
    old = db.one("SELECT * FROM agent.requests WHERE namespace=%s AND user_id=%s AND idempotency_key=%s",
                 (ns, identity.user_id, idempotency_key))
    if old:
        if old["content_hash"] != key_hash:
            raise HTTPException(409, "Idempotency key reused with different content")
        if old["state"] == "running":
            raise HTTPException(409, "Request already running")
        async def replay():
            yield sse("request", {"request_id": old["request_id"], "replayed": True})
            if old["state"] == "completed":
                yield sse("text", {"text": old["answer"]})
            yield sse("done", {"state": old["state"], "replayed": True})
        return StreamingResponse(replay(), media_type="text/event-stream")
    if request.app.state.inflight >= config["max_pending_requests"]:
        raise HTTPException(429, "Agent concurrency limit", headers={"Retry-After": "2"})
    lock_conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
    locked = lock_conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                              (f"chat:{ns}:{identity.user_id}:{body.session_id}",)).fetchone()[0]
    if not locked:
        lock_conn.close()
        raise HTTPException(409, "Another request in this conversation is running")
    rid = uuid.uuid4().hex
    try:
        db.execute("""INSERT INTO agent.requests(request_id,namespace,user_id,session_id,idempotency_key,content_hash,config,state)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'running')""",
            (rid, ns, identity.user_id, body.session_id, idempotency_key, key_hash, Jsonb(config)))
    except psycopg.errors.UniqueViolation:
        lock_conn.close()
        raise HTTPException(409, "Duplicate request in progress")
    except BaseException:
        lock_conn.close()
        raise
    request.app.state.inflight += 1

    async def stream():
        tr = RequestTrace(rid, config)
        answer_parts, state = [], "running"
        try:
            yield sse("request", {"request_id": rid, "config_version": config["version"]})
            async with asyncio.timeout(config["request_timeout_seconds"]):
                async for event, data in agent.answer(body.message, ns, identity, body.session_id,
                                                     authorization[7:], config, request.app.state.llm, tr):
                    if await request.is_disconnected():
                        raise asyncio.CancelledError()
                    if event == "text":
                        answer_parts.append(data["text"])
                    yield sse(event, data)
            state = "completed"
            with tr.span("commit_result"):
                with db.connect() as conn:
                    conn.execute("INSERT INTO agent.sessions VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (ns, identity.user_id, body.session_id))
                    for role, content in (("user", body.message), ("assistant", "".join(answer_parts))):
                        conn.execute("INSERT INTO agent.messages(namespace,user_id,session_id,request_id,role,content) VALUES (%s,%s,%s,%s,%s,%s)",
                                     (ns, identity.user_id, body.session_id, rid, role, content))
            yield sse("done", {"request_id": rid, "state": state})
        except (asyncio.CancelledError, GeneratorExit):
            state = "cancelled"
            tr.event("cancelled", provider_compute_cancellation="HTTP connection closed; provider compute termination not guaranteed")
            raise
        except Exception as exc:
            state = "failed"
            tr.event("failure", error_type=type(exc).__name__)
            yield sse("error", {"request_id": rid, "state": state,
                "code": "budget_exceeded" if isinstance(exc, ModelLimit) else "request_failed",
                "message": "Запрос остановлен. Неполный ответ не сохранён в историю.", "error_type": type(exc).__name__})
        finally:
            result = tr.finish(state)
            try:
                db.execute("UPDATE agent.requests SET state=%s,answer=%s,trace=%s WHERE request_id=%s",
                           (state, "".join(answer_parts) if state == "completed" else None, Jsonb(result), rid))
            finally:
                lock_conn.close()
                request.app.state.inflight -= 1
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/requests/{request_id}")
def get_request(request_id: str, identity=Depends(authenticate), ns=Depends(namespace)):
    row = db.one("""SELECT request_id,state,config,answer,trace FROM agent.requests
        WHERE request_id=%s AND namespace=%s AND user_id=%s""", (request_id, ns, identity.user_id))
    if not row:
        raise HTTPException(404, "Request not found")
    return row


@app.get("/sessions/{session_id}/messages")
def messages(session_id: str, identity=Depends(authenticate), ns=Depends(namespace)):
    return db.all_rows("""SELECT role,content FROM agent.messages
        WHERE namespace=%s AND user_id=%s AND session_id=%s ORDER BY id""", (ns, identity.user_id, session_id))


@app.get("/memories")
def list_memories(identity=Depends(authenticate), ns=Depends(namespace)):
    return db.all_rows("SELECT memory_id,memory_key,version,value FROM agent.memory WHERE namespace=%s AND user_id=%s AND NOT deleted",
                       (ns, identity.user_id))


@app.put("/memories/{key}")
def put_memory(key: str, body: Memory, identity=Depends(authenticate), ns=Depends(namespace)):
    if not 1 <= len(key) <= 100:
        raise HTTPException(422, "Invalid memory key")
    return rag.put_memory(ns, identity, key, body.value)


@app.delete("/memories/{key}")
def remove_memory(key: str, identity=Depends(authenticate), ns=Depends(namespace)):
    return rag.delete_memory(ns, identity, key)


@app.get("/proposals/{proposal_id}")
def get_proposal(proposal_id: str, identity=Depends(authenticate), ns=Depends(namespace)):
    row = db.one("SELECT proposal_id,payload,content_hash,status,ticket_id FROM agent.proposals WHERE proposal_id=%s AND namespace=%s AND user_id=%s",
                 (proposal_id, ns, identity.user_id))
    if not row:
        raise HTTPException(404, "Proposal not found")
    return row


@app.post("/proposals/{proposal_id}/confirm")
async def confirm(proposal_id: str, body: Confirmation, identity=Depends(authenticate), ns=Depends(namespace),
                  authorization: str = Header(), idempotency_key: str = Header(min_length=1, max_length=200),
                  x_test_fault: str = Header(default=""), x_admin_token: str = Header(default="")):
    import hmac
    fault = ""
    if x_test_fault and os.getenv("ADMIN_TOKEN") and hmac.compare_digest(x_admin_token, os.environ["ADMIN_TOKEN"]):
        fault = x_test_fault
    tr = RequestTrace(uuid.uuid4().hex, load_config())
    state = "failed"
    try:
        async with asyncio.timeout(35):
            with tr.span("confirmation"):
                result = await agent.confirm(proposal_id, idempotency_key, ns, identity, authorization[7:], body.content_hash, fault, tr)
                state = "completed"
                return result
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, "Domain action rejected")
    except (httpx.TransportError, TimeoutError):
        raise HTTPException(503, "Outcome uncertain; retry SAME proposal and idempotency key")
    finally:
        db.execute("""INSERT INTO agent.requests(request_id,namespace,user_id,session_id,idempotency_key,content_hash,config,state,trace)
            VALUES (%s,%s,%s,'confirmation',%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (tr.data["request_id"], ns, identity.user_id, "confirm:" + idempotency_key,
             fingerprint({"proposal_id":proposal_id,"content_hash":body.content_hash}), Jsonb(load_config()), state, Jsonb(tr.finish(state))))

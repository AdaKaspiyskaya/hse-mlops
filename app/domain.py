import os
import hmac
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb

from app import db
from app.security import ProposalArgs, authenticate, can_read_ticket, fingerprint, namespace, require_admin


@asynccontextmanager
async def lifespan(app):
    db.init_db()
    yield


app = FastAPI(title="NimbusDesk domain API", lifespan=lifespan)


@app.get("/health")
def health():
    db.one("SELECT 1 AS ok")
    return {"database": "healthy"}


@app.post("/admin/seed", dependencies=[Depends(require_admin)])
def seed(ns=Depends(namespace)):
    return db.seed_domain(ns)


@app.get("/account")
def get_account(identity=Depends(authenticate), ns=Depends(namespace)):
    row = db.one("SELECT payload FROM domain.accounts WHERE namespace=%s AND tenant_id=%s", (ns, identity.tenant_id))
    if not row:
        raise HTTPException(404, "Run seed first")
    return row["payload"]


@app.get("/status/{service_id}")
def service_status(service_id: str, identity=Depends(authenticate), ns=Depends(namespace)):
    if service_id not in {"upload", "auth", "search"}:
        raise HTTPException(422, "Unknown service")
    account = get_account(identity, ns)
    row = db.one("SELECT payload FROM domain.statuses WHERE namespace=%s AND region=%s AND service_id=%s",
                 (ns, account["region"], service_id))
    if not row:
        raise HTTPException(404, "Status not found")
    return row["payload"]


@app.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: str, identity=Depends(authenticate), ns=Depends(namespace)):
    row = db.one("SELECT payload FROM domain.tickets WHERE namespace=%s AND ticket_id=%s", (ns, ticket_id))
    if not row or not can_read_ticket(identity, row["payload"]):
        raise HTTPException(404, "Ticket not found or access denied")
    return row["payload"]


@app.post("/tickets")
def create_ticket(payload: ProposalArgs, identity=Depends(authenticate), ns=Depends(namespace),
                  idempotency_key: str = Header(min_length=1, max_length=200),
                  x_proposal_id: str = Header(default=""),
                  x_test_fault: str = Header(default=""), x_admin_token: str = Header(default="")):
    inject_lost_response = (x_test_fault == "lost_write_response_once" and
        ns.startswith(("eval-", "test-")) and bool(os.getenv("ADMIN_TOKEN")) and
        hmac.compare_digest(x_admin_token, os.environ["ADMIN_TOKEN"]))
    content_hash = fingerprint(payload.model_dump())
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"ticket:{ns}:{identity.user_id}:{idempotency_key}",))
        old = conn.execute("SELECT * FROM domain.idempotency WHERE namespace=%s AND user_id=%s AND key=%s",
                           (ns, identity.user_id, idempotency_key)).fetchone()
        if old:
            if old["content_hash"] != content_hash:
                raise HTTPException(409, "Idempotency key reused with different content")
            return old["result"]
        proposal = conn.execute("SELECT * FROM agent.proposals WHERE proposal_id=%s AND namespace=%s AND user_id=%s FOR UPDATE",
                                (x_proposal_id, ns, identity.user_id)).fetchone()
        if not proposal or proposal["content_hash"] != content_hash or proposal["status"] not in {"confirmed", "done"}:
            raise HTTPException(403, "Explicit confirmation of this proposal is required")
        if proposal["ticket_id"]:
            return conn.execute("SELECT payload FROM domain.tickets WHERE namespace=%s AND ticket_id=%s",
                                (ns, proposal["ticket_id"])).fetchone()["payload"]
        ticket = {**payload.model_dump(), "ticket_id": "T" + uuid.uuid4().hex[:12],
                  "user_id": identity.user_id, "tenant_id": identity.tenant_id, "status": "open"}
        conn.execute("INSERT INTO domain.tickets VALUES (%s,%s,%s,%s,%s)",
                     (ns, ticket["ticket_id"], identity.tenant_id, identity.user_id, Jsonb(ticket)))
        conn.execute("INSERT INTO domain.idempotency VALUES (%s,%s,%s,%s,%s)",
                     (ns, identity.user_id, idempotency_key, content_hash, Jsonb(ticket)))
        conn.execute("UPDATE agent.proposals SET status='done',ticket_id=%s WHERE proposal_id=%s",
                     (ticket["ticket_id"], x_proposal_id))
    # Transaction is COMMITTED before deliberately breaking this test-only response.
    if inject_lost_response:
        async def broken_response():
            yield b'{"ticket_id":'
            raise RuntimeError("Injected lost response after committed write")
        return StreamingResponse(broken_response(), media_type="application/json")
    return ticket

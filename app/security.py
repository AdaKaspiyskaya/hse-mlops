import hashlib
import hmac
import json
import os
from dataclasses import dataclass

from fastapi import Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.config import read_fixture


@dataclass(frozen=True)
class Identity:
    user_id: str
    tenant_id: str
    role: str


def identity_from_token(token):
    for row in read_fixture("service_state.json")["identities"]:
        expected = os.getenv("TOKEN_" + row["user_id"].upper(), "")
        if expected and hmac.compare_digest(token, expected):
            return Identity(**row)
    raise HTTPException(401, "Invalid access token")


def authenticate(authorization: str = Header(default="")):
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer token required")
    return identity_from_token(authorization[7:])


def require_admin(x_admin_token: str = Header(default="")):
    expected = os.getenv("ADMIN_TOKEN", "")
    if not expected or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(403, "Admin token required")


def namespace(x_namespace: str = Header(default="default", pattern=r"^[a-zA-Z0-9_-]{1,100}$")):
    return x_namespace


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SearchArgs(StrictModel):
    query: str = Field(min_length=1, max_length=4000)


class EmptyArgs(StrictModel):
    pass


class StatusArgs(StrictModel):
    service_id: str = Field(pattern=r"^(upload|auth|search)$")


class TicketArgs(StrictModel):
    ticket_id: str = Field(pattern=r"^T[A-Za-z0-9-]{1,80}$")


class ProposalArgs(StatusArgs):
    subject: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=4000)
    priority: str = Field(default="P3", pattern=r"^P[123]$")


TOOL_MODELS = {
    "search_knowledge": SearchArgs,
    "get_account": EmptyArgs,
    "get_service_status": StatusArgs,
    "get_ticket": TicketArgs,
    "create_ticket": ProposalArgs,
}


def tool_args(name, arguments):
    if name not in TOOL_MODELS:
        raise ValueError("Unknown tool")
    return TOOL_MODELS[name].model_validate(arguments).model_dump()


def can_read_ticket(identity, ticket):
    return ticket["tenant_id"] == identity.tenant_id and (
        identity.role == "operator" or ticket["user_id"] == identity.user_id
    )


def can_read_document(identity, document):
    return document["status"] == "current" and (
        document["scope"] == "public" or (
            document["tenant_id"] == identity.tenant_id and (
                document["scope"] == "tenant" or identity.role == "operator"
            )
        )
    )

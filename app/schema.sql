CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS agent;
CREATE SCHEMA IF NOT EXISTS domain;
CREATE TABLE IF NOT EXISTS domain.accounts (
 namespace text NOT NULL, tenant_id text NOT NULL, payload jsonb NOT NULL,
 PRIMARY KEY(namespace,tenant_id)
);
CREATE TABLE IF NOT EXISTS domain.statuses (
 namespace text NOT NULL, region text NOT NULL, service_id text NOT NULL, payload jsonb NOT NULL,
 PRIMARY KEY(namespace,region,service_id)
);
CREATE TABLE IF NOT EXISTS domain.tickets (
 namespace text NOT NULL, ticket_id text NOT NULL, tenant_id text NOT NULL, user_id text NOT NULL,
 payload jsonb NOT NULL, PRIMARY KEY(namespace,ticket_id)
);
CREATE TABLE IF NOT EXISTS domain.idempotency (
 namespace text NOT NULL, user_id text NOT NULL, key text NOT NULL, content_hash text NOT NULL,
 result jsonb NOT NULL, PRIMARY KEY(namespace,user_id,key)
);
CREATE TABLE IF NOT EXISTS agent.documents (
 document_id text NOT NULL, version integer NOT NULL, title text NOT NULL, text text NOT NULL,
 scope text NOT NULL, tenant_id text, status text NOT NULL, source_kind text NOT NULL,
 PRIMARY KEY(document_id,version)
);
CREATE TABLE IF NOT EXISTS agent.chunks (
 document_id text NOT NULL, version integer NOT NULL, chunk_id integer NOT NULL, text text NOT NULL,
 embedding vector(384) NOT NULL, index_version text NOT NULL,
 PRIMARY KEY(document_id,version,chunk_id),
 FOREIGN KEY(document_id,version) REFERENCES agent.documents(document_id,version) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS agent.sessions (
 namespace text NOT NULL, user_id text NOT NULL, session_id text NOT NULL,
 PRIMARY KEY(namespace,user_id,session_id)
);
CREATE TABLE IF NOT EXISTS agent.requests (
 request_id text PRIMARY KEY, namespace text NOT NULL, user_id text NOT NULL, session_id text NOT NULL,
 idempotency_key text NOT NULL, content_hash text NOT NULL, config jsonb NOT NULL,
 state text NOT NULL, answer text, trace jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(namespace,user_id,idempotency_key)
);
CREATE TABLE IF NOT EXISTS agent.messages (
 id bigserial PRIMARY KEY, namespace text NOT NULL, user_id text NOT NULL, session_id text NOT NULL,
 request_id text NOT NULL, role text NOT NULL, content text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS agent.memory (
 namespace text NOT NULL, user_id text NOT NULL, memory_key text NOT NULL,
 memory_id text NOT NULL, version integer NOT NULL, value text NOT NULL, deleted boolean NOT NULL DEFAULT false,
 PRIMARY KEY(namespace,user_id,memory_key)
);
CREATE TABLE IF NOT EXISTS agent.memory_vectors (
 namespace text NOT NULL, user_id text NOT NULL, memory_id text NOT NULL,
 version integer NOT NULL, embedding vector(384) NOT NULL,
 PRIMARY KEY(namespace,user_id,memory_id,version)
);
CREATE TABLE IF NOT EXISTS agent.proposals (
 proposal_id text PRIMARY KEY, namespace text NOT NULL, user_id text NOT NULL, session_id text NOT NULL,
 payload jsonb NOT NULL, content_hash text NOT NULL, status text NOT NULL DEFAULT 'pending',
 ticket_id text, created_at timestamptz NOT NULL DEFAULT now()
);

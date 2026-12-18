import json
import os
import time
import uuid

import httpx

BASE = os.getenv("AGENT_URL", "http://agent:8000")


async def wait_ready(client):
    import asyncio
    for _ in range(60):
        try:
            if (await client.get(BASE + "/health/live", timeout=2)).status_code == 200:
                return
        except httpx.TransportError:
            pass
        await asyncio.sleep(.5)
    raise RuntimeError("Agent startup timeout")


def headers(user="alice", ns="default", key=None):
    value = {"Authorization": "Bearer " + os.environ["TOKEN_" + user.upper()], "X-Namespace": ns}
    if key:
        value["Idempotency-Key"] = key
    return value


async def message(client, text, user="alice", session="s1", ns="default", config=None, key=None, on_text=None):
    payload = {"message": text, "session_id": session}
    if config:
        payload["config"] = config
    events, started, first = [], time.perf_counter(), None
    async with client.stream("POST", BASE + "/chat", json=payload,
                             headers=headers(user, ns, key or uuid.uuid4().hex)) as response:
        response.raise_for_status()
        kind = "message"
        async for line in response.aiter_lines():
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
                events.append({"event": kind, "data": data})
                if kind == "text" and data.get("text") and first is None:
                    first = time.perf_counter() - started
                if kind == "text" and on_text:
                    on_text(data["text"])
    request_id = next((e["data"]["request_id"] for e in events if e["event"] == "request"), None)
    state = next((e["data"]["state"] for e in reversed(events) if e["event"] in {"done", "error"}), "failed")
    trace = None
    if request_id:
        for _ in range(10):
            result = await client.get(BASE + "/requests/" + request_id, headers=headers(user, ns))
            if result.status_code == 200 and result.json()["state"] != "running":
                trace = result.json()["trace"]
                break
            import asyncio
            await asyncio.sleep(0.05)
    return {"request_id": request_id, "state": state,
            "answer": "".join(e["data"]["text"] for e in events if e["event"] == "text"),
            "proposals": [e["data"] for e in events if e["event"] == "proposal"],
            "events": events, "first_text_seconds": first, "duration_seconds": time.perf_counter() - started,
            "trace": trace}


async def seed_namespace(client, ns):
    response = await client.post(os.getenv("DOMAIN_URL", "http://domain:8000") + "/admin/seed",
                                 headers={"X-Admin-Token": os.environ["ADMIN_TOKEN"], "X-Namespace": ns})
    response.raise_for_status()


def json_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

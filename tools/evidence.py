"""Cancellation and persistence probes. No automatic claims about semantic answer quality."""
import argparse
import asyncio
import json
import uuid

import httpx

from app.config import ROOT
from tools.client import BASE, headers, json_file, message, seed_namespace, wait_ready

PATH = ROOT / "reports" / "persistence_probe.json"


async def main(phase):
    async with httpx.AsyncClient(timeout=180) as client:
        await wait_ready(client)
        if phase == "prepare":
            data = {"namespace":"test-preserve-"+uuid.uuid4().hex, "phases":[]}
            await seed_namespace(client, data["namespace"])
            result = await client.put(BASE + "/memories/persistence",json={"value":"Инструкции для Linux"},headers=headers(ns=data["namespace"]))
            result.raise_for_status()
            data["memory"] = result.json()
        else:
            data = json.loads(PATH.read_text(encoding="utf-8"))
        ns = data["namespace"]
        response = await client.get(BASE + "/memories", headers=headers(ns=ns))
        response.raise_for_status()
        records = response.json()
        assert any(r["memory_id"]==data["memory"]["memory_id"] and r["version"]==data["memory"]["version"] for r in records)
        result = await message(client,"Какой формат инструкций я просила использовать?",ns=ns,session="preserved-session")
        data["phases"].append({"phase":phase,"memory":records,"request":result})
        if phase == "rollback":
            response = await client.get(BASE + "/sessions/preserved-session/messages",headers=headers(ns=ns))
            response.raise_for_status()
            data["messages_after_rollback"] = response.json()
            assert len(data["messages_after_rollback"]) >= 6
        json_file(PATH,data)
        print("Persistence phase:",phase,"state:",result["state"],"actual version:",(result["trace"] or {}).get("config",{}).get("version"))
        if phase == "cancel":
            rid, kind = None, ""
            async with client.stream("POST",BASE+"/chat",json={"session_id":"cancel-test","message":"Какой сейчас тариф организации?"},
                                      headers=headers(ns=ns,key=uuid.uuid4().hex)) as stream:
                async for line in stream.aiter_lines():
                    if line.startswith("event: "):
                        kind = line[7:]
                    if line.startswith("data: "):
                        payload = json.loads(line[6:])
                        if payload.get("request_id"):
                            rid = payload["request_id"]
                        if kind == "status" and payload.get("stage") == "generating":
                            break
            for _ in range(60):
                response = await client.get(BASE+"/requests/"+rid,headers=headers(ns=ns))
                response.raise_for_status()
                record = response.json()
                if record["state"] != "running":
                    assert record["state"] == "cancelled"
                    history=await client.get(BASE+'/sessions/cancel-test/messages',headers=headers(ns=ns))
                    history.raise_for_status()
                    assert not history.json()
                    record['history_messages_after_cancel']=len(history.json())
                    json_file(ROOT/"reports"/"traces"/"cancelled.json",record)
                    print("Confirmed real HTTP client cancellation:",rid)
                    break
                await asyncio.sleep(.2)
            else:
                raise RuntimeError("Cancellation did not settle")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase",choices=["prepare","candidate","rollback","cancel"])
    asyncio.run(main(parser.parse_args().phase))

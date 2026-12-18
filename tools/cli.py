"""Minimal client. Run inside domain container so container restarts do not kill it."""
import argparse
import asyncio
import json
import uuid

import httpx

from tools.client import BASE, headers, message


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("operation", choices=["chat", "remember", "forget", "memories", "confirm", "trace"])
    p.add_argument("text", nargs="?", default="")
    p.add_argument("--user", default="alice", choices=["alice", "anton", "olga", "boris"])
    p.add_argument("--session", default="s1")
    p.add_argument("--namespace", default="default")
    p.add_argument("--config", choices=["baseline", "candidate"])
    p.add_argument("--key", default="preference")
    args = p.parse_args()
    h = headers(args.user, args.namespace, args.key)
    async with httpx.AsyncClient(timeout=180) as client:
        if args.operation == "chat":
            result = await message(client, args.text, args.user, args.session, args.namespace, args.config,
                                   on_text=lambda text: print(text, end="", flush=True))
            print()
            print(json.dumps({k:result[k] for k in ("request_id", "state", "proposals")}, ensure_ascii=False, indent=2))
            return
        if args.operation == "remember":
            response = await client.put(BASE + "/memories/" + args.key, json={"value": args.text}, headers=h)
        elif args.operation == "forget":
            response = await client.delete(BASE + "/memories/" + args.key, headers=h)
        elif args.operation == "memories":
            response = await client.get(BASE + "/memories", headers=h)
        elif args.operation == "trace":
            response = await client.get(BASE + "/requests/" + args.text, headers=h)
        else:
            proposal = await client.get(BASE + "/proposals/" + args.text, headers=h)
            proposal.raise_for_status()
            response = await client.post(BASE + "/proposals/" + args.text + "/confirm",
                json={"content_hash": proposal.json()["content_hash"]}, headers=h)
        response.raise_for_status()
        print(json.dumps(response.json(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())

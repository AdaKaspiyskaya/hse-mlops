import asyncio
import json
import os
import sys

import httpx


async def main():
    command = sys.argv[1]
    async with httpx.AsyncClient(timeout=900) as client:
        if command == "health":
            response = await client.get("http://localhost:8000/health")
        elif command == "seed":
            response = await client.post("http://localhost:8000/admin/seed", headers={"X-Admin-Token": os.environ["ADMIN_TOKEN"]})
        else:
            raise SystemExit("Unknown command")
        response.raise_for_status()
        result = response.json()
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if command == "health" and any(result.get(key) != "healthy" for key in ("database", "vector_store", "domain", "tracing")):
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())

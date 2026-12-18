import argparse
import asyncio
import math
import statistics
import time
import uuid
from datetime import datetime, timezone

import httpx

from app.config import ROOT, load_config
from app import db
from tools.client import json_file, message, seed_namespace

MIX = ["Сколько дней хранится корзина на Team?", "Какой сейчас тариф нашей организации?",
       "Можно ли загрузить файл 800 МиБ на Team?", "Есть ли сейчас проблемы с загрузкой у нас?"]


def percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(values) * p) - 1)]


async def run(config, concurrency, requests):
    ns = "load-" + uuid.uuid4().hex
    async with httpx.AsyncClient(timeout=180) as client:
        await seed_namespace(client, ns)
        warmup = await message(client, MIX[0], ns=ns, session="warmup", config=config)
        if warmup["state"] != "completed":
            raise RuntimeError("Warmup failed: real model access must work before load test")
        sem = asyncio.Semaphore(concurrency)
        async def sample(i):
            async with sem:
                started_sample = time.perf_counter()
                try:
                    result = await message(client, MIX[i % len(MIX)], ns=ns, session=f"s{i}", config=config)
                    return {"index": i, "question": MIX[i % len(MIX)], **result}
                except Exception as exc:
                    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                    return {"index": i, "state": "failed", "error_type": type(exc).__name__, "http_status": status,
                            "duration_seconds":time.perf_counter()-started_sample,"first_text_seconds":None}
        started = time.perf_counter()
        rows = await asyncio.gather(*(sample(i) for i in range(requests)))
        duration = time.perf_counter() - started
    success = [r for r in rows if r["state"] == "completed"]
    first = [r["first_text_seconds"] for r in rows if r.get("first_text_seconds") is not None]
    total = [r["duration_seconds"] for r in rows if r.get("duration_seconds") is not None]
    summary = {"config": load_config(config), "concurrency": concurrency, "requests": requests,
        "successes": len(success), "errors": requests - len(success), "success_rate": len(success) / requests,
        "throughput_requests_per_second": requests / duration,
        "successful_requests_per_second":len(success) / duration, "elapsed_seconds":duration,
        "first_text_p50": percentile(first, .5), "first_text_p95": percentile(first, .95),
        "first_text_sample_count":len(first),
        "total_p50": percentile(total, .5), "total_p95": percentile(total, .95),
        "p95_limitation": "30 samples give a noisy tail estimate; all raw samples are retained",
        "warmup": warmup, "samples": rows}
    path = ROOT / "reports" / "runs" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"-load-{config}-{concurrency}.json")
    json_file(path, summary)
    print(path)
    print({k:v for k,v in summary.items() if k not in {"samples", "warmup", "config"}})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--config", choices=["baseline", "candidate"], required=True)
    p.add_argument("--concurrency", type=int, choices=[1,4,8], required=True)
    p.add_argument("--requests", type=int, default=30)
    a = p.parse_args()
    with db.connect() as lock:
        if not lock.execute("SELECT pg_try_advisory_xact_lock(3080042) AS locked").fetchone()["locked"]:
            raise SystemExit("Another load test is running; execute levels sequentially")
        asyncio.run(run(a.config, a.concurrency, a.requests))

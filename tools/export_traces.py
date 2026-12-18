"""Export measured JSON contexts plus Jaeger traces found by the common request.id tag."""
import asyncio
import json

import httpx

from app.config import ROOT
from tools.client import json_file
from tools.summarize import final_runs


async def main():
    runs=final_runs()
    base=runs.get("baseline")
    if not base:
        raise SystemExit("No completed baseline")
    examples={"ordinary":"eval-01-r1.json", "multiple_tools":"eval-08-r1.json", "recovery":"eval-17-r1.json"}
    exports={}
    for label,file in examples.items():
        case=json.loads((base/file).read_text(encoding="utf-8"))
        json_file(ROOT/"reports"/"traces"/(label+".json"),case)
        exports[label]=[s["request_id"] for s in case["steps"] if s.get("request_id")]
        exports[label]+=[c["request_id"] for c in case.get("confirmation_traces",[])]
    cancel=ROOT/"reports"/"traces"/"cancelled.json"
    if cancel.exists():
        exports["cancelled"]=[json.loads(cancel.read_text(encoding="utf-8"))["request_id"]]
    async with httpx.AsyncClient(timeout=20) as client:
        for label,request_ids in exports.items():
            data=[]
            for rid in request_ids:
                for attempt in range(8):
                    response=await client.get("http://jaeger:16686/api/traces",params={
                        "service":"nimbusdesk-agent", "tags":json.dumps({"request.id":rid}),
                        "limit":20, "lookback":"24h"})
                    response.raise_for_status()
                    if response.json().get('data'):
                        break
                    await asyncio.sleep(1)
                if not response.json().get('data'):
                    raise RuntimeError('No Jaeger spans exported for request '+rid)
                data.append({"request_id":rid,"jaeger":response.json()})
            json_file(ROOT/"reports"/"traces"/(label+"-jaeger.json"),data)
            print(label,request_ids,"traces:",sum(len(d["jaeger"].get("data",[])) for d in data))
    json_file(ROOT/"reports"/"traces"/"index.json",exports)


if __name__ == "__main__":
    asyncio.run(main())

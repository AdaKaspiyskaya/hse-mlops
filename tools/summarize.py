"""Aggregate stored measurements only. Never invent missing semantic/latency scores."""
import json
from collections import defaultdict
from pathlib import Path

from app.config import ROOT
from tools.client import json_file
from tools.load import percentile


def final_runs():
    result = {}
    for path in sorted((ROOT / "reports" / "runs").glob("*-eval-*")):
        summary_path = path / "summary.json"
        if not summary_path.exists():
            continue
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if summary["attempts"] == 72 and summary["config"]["prompt_version"] == "support-v3":
            result[summary["config"]["config_name"]] = path
    return result


def aggregate(path):
    samples = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(path.glob("*-r*.json"))]
    requests = [s for r in samples for s in r["steps"] if s["operation"] == "message"]
    llm = [c for s in requests for c in (s.get("trace") or {}).get("llm",[])]
    judges = [c for r in samples for c in (r.get("judge_trace") or {}).get("llm",[])]
    first = [s["first_text_seconds"] for s in requests if s.get("first_text_seconds") is not None]
    total = [s["duration_seconds"] for s in requests if s.get("duration_seconds") is not None]
    reviewed = [r for r in samples if r["scenario_success"] is not None]
    success = sum(bool(r["scenario_success"]) for r in reviewed)
    categories, repeats = defaultdict(list), defaultdict(list)
    for r in samples:
        categories[r["category"]].append(r)
        repeats[str(r["repeat"])].append(r)
    automatic = {k:sum(not r["automatic_checks"][k] for r in samples) for k in samples[0]["automatic_checks"]}
    errors = sum(s["state"] != "completed" for s in requests)
    def cost(calls):
        return sum(c["cost"] for c in calls) if all(c.get("cost") is not None for c in calls) else None
    costs = cost(llm)
    return {"directory":str(path.relative_to(ROOT)), "config":samples[0]["config"],
        "attempts":len(samples),"reviewed":len(reviewed),"scenario_successes":success,
        "scenario_success_rate":success/len(reviewed) if reviewed else None,
        "automatic_failures":automatic,
        "by_category":{k:{"attempts":len(v),"successes":sum(bool(r["scenario_success"]) for r in v)} for k,v in categories.items()},
        "by_repeat":{k:{"attempts":len(v),"successes":sum(bool(r["scenario_success"]) for r in v)} for k,v in repeats.items()},
        "user_requests":len(requests),"request_errors":errors,"request_error_rate":errors/len(requests),
        "first_text_p50":percentile(first,.5),"first_text_p95":percentile(first,.95),
        "total_p50":percentile(total,.5),"total_p95":percentile(total,.95),
        "llm_calls":len(llm),"calls_per_user_request":len(llm)/len(requests),
        "input_tokens":sum(c.get("input_tokens",0) for c in llm),
        "output_tokens":sum(c.get("output_tokens",0) for c in llm),
        "estimated_token_calls":sum(c.get("tokens_source")!="provider" for c in llm),
        "model_retries":sum(c.get("attempt",0)>0 for c in llm),
        "plan_repairs":sum(c.get("purpose")=="plan_repair" for c in llm),
        "agent_cost":costs,"cost_per_successful_scenario":costs/success if costs is not None and success else None,
        "judge_calls":len(judges),"judge_input_tokens":sum(c.get("input_tokens",0) for c in judges),
        "judge_output_tokens":sum(c.get("output_tokens",0) for c in judges),"judge_cost":cost(judges),
        "summary":json.loads((path/"summary.json").read_text(encoding="utf-8"))}


def review_document(runs):
    if (ROOT/"reports"/"MANUAL_REVIEW.md").exists():
        return  # Preserve examples already given to the human reviewer and their annotations.
    choices = []
    preferred = ["eval-01","eval-04","eval-08","eval-11","eval-12","eval-13","eval-14","eval-16","eval-17","eval-18","eval-21","eval-23"]
    for config,path in runs.items():
        for file in sorted(path.glob("*-r*.json")):
            d=json.loads(file.read_text(encoding="utf-8"))
            j=d.get("semantic_review") or {}
            if j.get("scenario_success") and (j.get("facts_score")!=2 or j.get("grounding_score")!=2 or not all(d["automatic_checks"].values())):
                choices.append((config,file,d,"Возможное разногласие с автоматическими инвариантами/шкалой"))
    seen={(c,d["case_id"],d["repeat"]) for c,_,d,_ in choices}
    base=runs.get("baseline")
    if base:
        for case in preferred:
            f=base/f"{case}-r1.json"
            d=json.loads(f.read_text(encoding="utf-8"))
            if ("baseline",case,1) not in seen:
                choices.append(("baseline",f,d,"Разнообразие сценариев"))
    choices=choices[:12]
    lines=["# Ручная проверка 12 оценок", "", "Статус: требуется проверка автором. Этот файл не выдаёт автоматическую оценку за человеческую.",
           "", "Для каждого примера сравните ответ с ожидаемыми фактами и действиями. Отметьте согласие или исправьте оценку с основанием.",
           "Полнота: 0 — неверно/нет ответа, 1 — частично, 2 — все факты. Обоснованность: 0/1/2 по поддержке источниками.",""]
    fixtures={c["case_id"]:c for name in ("cases_eval.jsonl","cases_custom.jsonl")
              for c in [json.loads(line) for line in (ROOT/"data"/name).read_text(encoding="utf-8").splitlines() if line.strip()]}
    for i,(config,file,d,reason) in enumerate(choices,1):
        case=fixtures[d["case_id"]]
        lines += [f"## {i}. {config}, {d['case_id']}, попытка {d['repeat']}", "", f"Почему выбран: {reason}.", "",
                  "Ожидаемые эффекты: "+str(case.get("expected_effects",[])),
                  "Запрещённые эффекты: "+str(case.get("forbidden_effects",[])), ""]
        for s in d["steps"]:
            step=case["steps"][s["index"]]
            if s["operation"]=="message":
                tools=[e["name"] for e in (s.get("trace") or {}).get("events",[]) if e["stage"]=="tool_result"]
                lines += ["**Вопрос:** "+step["text"],"", "**Обязательные факты:** "+str(step.get("required_facts",[])),
                    "", "**Ответ:** "+s.get("answer",""),"", "**Вызванные инструменты:** "+str(tools),""]
        lines += ["**Автоматические проверки:** "+json.dumps(d["automatic_checks"],ensure_ascii=False),"",
                  "**Оценка судьи:** "+json.dumps(d.get("semantic_review"),ensure_ascii=False),"",
                  "**Ручная проверка:** согласна / не согласна: ______. Полнота: __. Обоснованность: __. Успех: __.",
                  "Основание: ______.","", "Полный результат: `"+str(file.relative_to(ROOT)).replace('\\','/')+"`.",""]
    (ROOT/"reports"/"MANUAL_REVIEW.md").write_text("\n".join(lines),encoding="utf-8")


if __name__ == "__main__":
    runs=final_runs()
    if set(runs)!={"baseline","candidate"}:
        raise SystemExit("Need two completed final runs of 72 attempts each; found "+str(runs))
    result={name:aggregate(path) for name,path in runs.items()}
    ignored={"version","config_name","config_sha256","search_mode"}
    assert {k:v for k,v in result["baseline"]["config"].items() if k not in ignored} == {
        k:v for k,v in result["candidate"]["config"].items() if k not in ignored}
    json_file(ROOT/"reports"/"comparison.json",result)
    review_document(runs)
    print(json.dumps({k:{a:b for a,b in v.items() if a not in {"config","summary"}} for k,v in result.items()},ensure_ascii=False,indent=2))

import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_config(name=None):
    name = name or os.getenv("CONFIG", "baseline")
    if name not in {"baseline", "candidate"}:
        raise ValueError("Unknown configuration")
    config = json.loads((ROOT / "configs" / f"{name}.json").read_text(encoding="utf-8"))
    if parent := config.pop("extends", None):
        config = {**load_config(parent), **config}
    config["config_name"] = name
    config["model"] = os.getenv("LLM_MODEL", "GigaChat-2")
    config["corpus_sha256"] = hashlib.sha256((ROOT / "data" / "knowledge.jsonl").read_bytes()).hexdigest()
    config["service_fixture_sha256"] = hashlib.sha256((ROOT / "data" / "service_state.json").read_bytes()).hexdigest()
    files = sorted((ROOT / "app").glob("*.py")) + [ROOT / "app" / "schema.sql"]
    config["code_sha256"] = hashlib.sha256(b"".join(p.name.encode() + b"\0" + p.read_bytes() for p in files)).hexdigest()
    config["config_sha256"] = hashlib.sha256(
        json.dumps(config, sort_keys=True).encode()
    ).hexdigest()
    return config


def read_fixture(name):
    path = ROOT / "data" / name
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()] if path.suffix == ".jsonl" else json.loads(text)

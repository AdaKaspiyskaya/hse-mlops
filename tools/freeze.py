"""Record non-secret source/data/config fingerprints before final experiments."""
import hashlib
import json
from datetime import datetime, timezone

from app.config import ROOT, load_config

paths = [*sorted((ROOT / "app").glob("*.py")), ROOT / "app" / "schema.sql",
         *sorted((ROOT / "tools").glob("*.py")), *sorted((ROOT / "configs").glob("*.json")),
         *sorted((ROOT / "data").glob("*.json*")), ROOT / "requirements.lock.txt", ROOT / "docker-compose.yaml"]
manifest = {"recorded_at":datetime.now(timezone.utc).isoformat(),
    "baseline":load_config("baseline"), "candidate":load_config("candidate"),
    "files":{str(p.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}}
(ROOT / "reports" / "experiment_manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")
print("Saved reports/experiment_manifest.json (no credentials)")

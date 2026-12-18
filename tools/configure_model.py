"""Change only LLM_MODEL in local .env without printing any other settings."""
import re
import sys
from pathlib import Path

name = sys.argv[1]
if not re.fullmatch(r"[A-Za-z0-9_./:-]{1,120}", name):
    raise SystemExit("Invalid model identifier")
path = Path(__file__).resolve().parents[1] / ".env"
text = path.read_text(encoding="utf-8")
text = re.sub(r"^LLM_MODEL=.*$", "LLM_MODEL=" + name, text, flags=re.MULTILINE)
path.write_text(text, encoding="utf-8")
print("Configured model:", name)

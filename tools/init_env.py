"""Create local secrets without printing them or overwriting existing .env."""
import secrets
from pathlib import Path

root = Path(__file__).resolve().parents[1]
target = root / ".env"
if target.exists():
    print(".env already exists; unchanged")
else:
    text = (root / ".env.example").read_text(encoding="utf-8")
    text = text.replace("replace-with-local-random-value", "{}")
    # Distinct secrets for every identity and the administrative endpoint.
    while "{}" in text:
        text = text.replace("{}", secrets.token_urlsafe(32), 1)
    target.write_text(text, encoding="utf-8")
    print("Created .env with separate random tokens. Add LLM credentials locally.")

"""Download the public CA from the official source; TLS verification stays enabled."""
import hashlib
import re
import ssl
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parents[1]
url = "https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt"
target = root / "certs" / "russian_trusted_root_ca_pem.crt"
target.parent.mkdir(exist_ok=True)
if not target.exists():
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read()
    ssl.PEM_cert_to_DER_cert(data.decode("ascii"))
    target.write_bytes(data)
data = target.read_bytes()
ssl.create_default_context().load_verify_locations(cafile=str(target))
env = root / ".env"
text = env.read_text(encoding="utf-8")
line = "LLM_CA_FILE=/app/certs/russian_trusted_root_ca_pem.crt"
text = re.sub(r"^LLM_CA_FILE=.*$", line, text, flags=re.MULTILINE) if "LLM_CA_FILE=" in text else text + "\n" + line + "\n"
env.write_text(text, encoding="utf-8")
print("Configured application-only GigaChat CA. Source:", url)
print("Public CA SHA256:", hashlib.sha256(data).hexdigest())

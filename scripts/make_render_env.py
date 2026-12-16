"""Write secrets/render.env: the SECRET settings Render needs, taken from .env, ready to paste into
Render -> Environment -> "Add from .env". The file is git-ignored; nothing is printed except key names."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET_KEYS = ["ALPACA_API_KEY", "ALPACA_SECRET_KEY", "GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3",
               "GMAIL_ADDRESS", "GMAIL_TOKEN_JSON", "PUBLISH_SIGNING_KEY", "SEC_USER_AGENT"]

env = {}
for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
    m = re.match(r"^([A-Z_0-9]+)=(.*)$", line.strip())
    if m:
        env[m.group(1)] = m.group(2).split("  #")[0].strip()
out = [f"{k}={env[k]}" for k in SECRET_KEYS if env.get(k)]
if env.get("NEON_DATABASE_URL"):
    out.append(f"DATABASE_URL={env['NEON_DATABASE_URL']}")   # the cloud uses Neon, not the laptop file
missing = [k for k in SECRET_KEYS + ["NEON_DATABASE_URL"] if not env.get(k)]
(ROOT / "secrets").mkdir(exist_ok=True)
(ROOT / "secrets" / "render.env").write_text("\n".join(out) + "\n", encoding="utf-8")
print("wrote secrets/render.env with:", ", ".join(l.split("=", 1)[0] for l in out))
print("missing (fill in first):", ", ".join(missing) or "none")

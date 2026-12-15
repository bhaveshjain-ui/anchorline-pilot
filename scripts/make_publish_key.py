"""Create the signing key for the public dashboard (once). Writes PUBLISH_URL + PUBLISH_SIGNING_KEY into .env
(git-ignored) and prints ONLY the public key, which is safe to put on Vercel as PUBLISH_PUBLIC_KEY."""
from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ENV = Path(__file__).resolve().parents[1] / ".env"
URL = sys.argv[1] if len(sys.argv) > 1 else "https://anchorline-pilot-two.vercel.app"

text = ENV.read_text(encoding="utf-8")
m = re.search(r"(?m)^PUBLISH_SIGNING_KEY=(\S+)", text)
if m:
    priv = Ed25519PrivateKey.from_private_bytes(base64.b64decode(m.group(1)))
else:
    priv = Ed25519PrivateKey.generate()
    raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    text = re.sub(r"(?m)^PUBLISH_(URL|SECRET|SIGNING_KEY)=.*\n?", "", text)
    block = (f"# Public read-only dashboard on Vercel (private signing key: never share)\n"
             f"PUBLISH_URL={URL}\nPUBLISH_SIGNING_KEY={base64.b64encode(raw).decode()}\n")
    text = text.replace("RUN_SCHEDULER=", block + "RUN_SCHEDULER=", 1) if "RUN_SCHEDULER=" in text else text + block
    ENV.write_text(text, encoding="utf-8")
pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
print("PUBLISH_PUBLIC_KEY=" + base64.b64encode(pub).decode())

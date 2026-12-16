"""One-time Gmail sign-in (OAuth, no password). Run on the laptop:

    .venv\\Scripts\\python scripts\\gmail_signin.py [path\\to\\client_secret.json]

- opens the browser; sign in with the BOT Gmail and allow "send" and "read/mark" access
- scopes requested: gmail.send + gmail.modify (nothing else)
- saves secrets/gmail_token.json (git-ignored) and writes GMAIL_TOKEN_JSON + GMAIL_ADDRESS into .env
- prints only the signed-in address and the next step; the token is never printed."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.modify"]


def set_env_line(text: str, key: str, value: str) -> str:
    line = f"{key}={value}"
    if re.search(rf"(?m)^{re.escape(key)}=.*$", text):
        return re.sub(rf"(?m)^{re.escape(key)}=.*$", lambda _: line, text)
    return text.rstrip("\n") + "\n" + line + "\n"


def main() -> int:
    client_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "secrets" / "gmail_client.json"
    if not client_file.exists():
        print(f"Client file not found: {client_file}\nDownload the OAuth 'Desktop app' client JSON from Google Cloud "
              f"and save it there (or pass its path).")
        return 1
    from google_auth_oauthlib.flow import InstalledAppFlow
    import httpx

    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline",
                                  authorization_prompt_message="A browser window opened: sign in with the BOT Gmail.",
                                  success_message="Signed in. You can close this tab and go back to Claude.")
    if not creds.refresh_token:
        print("Google did not return a refresh token. Remove the app's access at myaccount.google.com/permissions "
              "and run this again.")
        return 1
    r = httpx.get("https://gmail.googleapis.com/gmail/v1/users/me/profile",
                  headers={"Authorization": f"Bearer {creds.token}"}, timeout=20)
    r.raise_for_status()
    address = r.json()["emailAddress"]
    token = {"client_id": creds.client_id, "client_secret": creds.client_secret,
             "refresh_token": creds.refresh_token, "token_uri": creds.token_uri or "https://oauth2.googleapis.com/token"}
    (ROOT / "secrets").mkdir(exist_ok=True)
    (ROOT / "secrets" / "gmail_token.json").write_text(json.dumps(token), encoding="utf-8")
    env = ROOT / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    text = set_env_line(text, "GMAIL_TOKEN_JSON", json.dumps(token, separators=(",", ":")))
    text = set_env_line(text, "GMAIL_ADDRESS", address)
    env.write_text(text, encoding="utf-8")
    print(f"Signed in as {address}. Saved the sign-in to .env and secrets/gmail_token.json (both kept out of git).")
    print("Next step: go back to Claude and say 'Gmail done'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

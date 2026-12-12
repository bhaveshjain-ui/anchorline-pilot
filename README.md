# Anchorline Pilot

Autonomous, news-driven **paper** trading pilot for Anchorline Capital (school end-term project).
Runs unattended 14–18 Dec 2026 on an Alpaca paper account. See `docs/BRIEF.md` and `CLAUDE.md`.

```bash
python -m venv .venv && . .venv/Scripts/activate   # Windows Git Bash
pip install -r requirements.txt
cp .env.example .env                                # fill in keys
alembic upgrade head && python scripts/init_db.py
pytest -q
uvicorn app.main:app --reload                        # GET /health
```

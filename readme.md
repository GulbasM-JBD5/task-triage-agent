# TaskTriage AI Agent

Autonomous operational ticket triage agent built for **Agent Stack 48**.

## Workflow (`01 Reason -> 02 Connect -> 03 Act -> 04 Prove`)
- **01 Reason:** Classifies tickets (`Incident / Technical Bug`, `Finance & Legal`, `General Request`), assigns priority (`HIGH`, `MEDIUM`, `LOW`), urgency score (`0-100`), and target SLA. Supports OpenAI API when `OPENAI_API_KEY` is provided, with an automatic rule-based fallback.
- **02 Connect:** Checks SQLite history for exact duplicates (`DUPLICATE_FLAGGED`) and overlapping keywords across recent tickets.
- **03 Act:** Persists tasks and state transitions (`OPEN` -> `RESOLVED`) in SQLite and routes to the target department.
- **04 Prove:** Generates a structured audit log for every triage and resolution action.

## Tech Stack
- **Backend:** FastAPI, Uvicorn, Pydantic
- **Storage:** SQLite (`tasks.db`)
- **Frontend:** Dark-minimalist HTML/CSS/JS dashboard

## Run Locally
```bash
pip install fastapi uvicorn pydantic
uvicorn app:app --reload
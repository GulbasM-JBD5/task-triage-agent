import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="TaskTriage AI Agent")


def init_db():
    conn = sqlite3.connect("tasks.db")
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message TEXT,
            category TEXT,
            priority TEXT,
            department TEXT,
            sla_target TEXT,
            urgency_score INTEGER,
            engine_mode TEXT,
            status TEXT,
            created_at TEXT
        )
    """)
    conn.commit()
    conn.close()


init_db()


class TicketRequest(BaseModel):
    message: str


def extract_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-zA-Z0-9_]+", text.lower())
    stop_words = {
        "the", "and", "for", "with", "this", "that", "from", "into",
        "are", "was", "were", "have", "has", "please", "need", "new"
    }
    return {w for w in words if len(w) >= 3 and w not in stop_words}


def classify_with_openai(message: str) -> dict | None:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return None

    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
    prompt = (
        "You are an operational triage agent. Analyze the ticket and return ONLY valid JSON "
        "with keys: category (one of 'Incident / Technical Bug', 'Finance & Legal', 'General Request'), "
        "priority (one of 'HIGH', 'MEDIUM', 'LOW'), "
        "department (one of 'Backend Engineering', 'Operations & Finance', 'Customer Support'), "
        "sla_target (e.g. '15 mins', '1 hour', '4 hours', '24 hours'), "
        "urgency_score (integer 1-100), "
        "rationale (concise 1-sentence reason).\n\n"
        f"Ticket: {message}"
    )

    payload = {
        "model": model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "Output strict JSON only."},
            {"role": "user", "content": prompt}
        ]
    }

    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            return {
                "category": parsed.get("category", "General Request"),
                "priority": parsed.get("priority", "MEDIUM"),
                "department": parsed.get("department", "Customer Support"),
                "sla_target": parsed.get("sla_target", "4 hours"),
                "urgency_score": max(1, min(100, int(parsed.get("urgency_score", 50)))),
                "rationale": parsed.get("rationale", "Classified via LLM reasoning."),
                "engine_mode": f"LLM ({model})"
            }
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
        return None


def classify_heuristic(text: str) -> dict:
    lower = text.lower()
    urgent_keywords = [
        "urgent", "asap", "immediately", "critical", "500",
        "crash", "down", "outage", "production", "blocker"
    ]
    matched_urgent = [w for w in urgent_keywords if w in lower]
    urgency_score = min(100, 25 + len(matched_urgent) * 20 + (10 if len(text) > 85 else 0))

    tech_kw = [
        "500", "404", "crash", "down", "error", "bug", "api",
        "server", "database", "db", "timeout", "deployment", "latency"
    ]
    finance_kw = [
        "invoice", "contract", "budget", "payment", "billing",
        "refund", "pricing", "legal", "compliance", "renewal"
    ]

    if any(w in lower for w in tech_kw):
        category = "Incident / Technical Bug"
        priority = "HIGH" if urgency_score >= 50 else "MEDIUM"
        department = "Backend Engineering"
        sla_target = "15 mins" if priority == "HIGH" else "2 hours"
        rationale = "Detected system failure, API/service error, or infrastructure incident indicators."
    elif any(w in lower for w in finance_kw):
        category = "Finance & Legal"
        priority = "HIGH" if urgency_score >= 70 else "MEDIUM"
        department = "Operations & Finance"
        sla_target = "1 hour" if priority == "HIGH" else "4 hours"
        rationale = "Detected billing, invoice, contract, or financial/legal workflow terms."
    else:
        category = "General Request"
        priority = "HIGH" if urgency_score >= 70 else ("MEDIUM" if urgency_score >= 50 else "LOW")
        department = "Customer Support"
        sla_target = "1 hour" if priority == "HIGH" else ("4 hours" if priority == "MEDIUM" else "24 hours")
        rationale = "Classified as a standard operational or support inquiry."

    return {
        "category": category,
        "priority": priority,
        "department": department,
        "sla_target": sla_target,
        "urgency_score": urgency_score,
        "rationale": rationale,
        "engine_mode": "Rule-Based Fallback"
    }


@app.post("/agent/triage")
def run_agent(req: TicketRequest):
    text = req.message.strip()
    lower = text.lower()
    steps = []

    # 01 Reason
    decision = classify_with_openai(text) or classify_heuristic(text)
    category = decision["category"]
    priority = decision["priority"]
    department = decision["department"]
    sla_target = decision["sla_target"]
    urgency_score = decision["urgency_score"]
    rationale = decision["rationale"]
    engine_mode = decision["engine_mode"]

    steps.append({
        "step": "01 Reason",
        "detail": (
            f"Mode={engine_mode} | Category='{category}' | Priority='{priority}' | "
            f"Urgency={urgency_score}/100 | SLA={sla_target} | Route='{department}'. "
            f"Rationale: {rationale}"
        )
    })

    # 02 Connect
    conn = sqlite3.connect("tasks.db")
    cur = conn.cursor()
    cur.execute("SELECT id, status FROM tasks WHERE LOWER(message) = ?", (lower,))
    exact_match = cur.fetchone()

    cur.execute("SELECT id, message, status FROM tasks ORDER BY id DESC LIMIT 30")
    recent_rows = cur.fetchall()
    current_tokens = extract_tokens(text)

    related_task = None
    best_overlap = 0
    for r_id, r_msg, _ in recent_rows:
        if r_msg.strip().lower() == lower:
            continue
        overlap = len(current_tokens.intersection(extract_tokens(r_msg)))
        if overlap >= 2 and overlap > best_overlap:
            best_overlap = overlap
            related_task = (r_id, overlap)

    if exact_match:
        status = "DUPLICATE_FLAGGED"
        connect_detail = (
            f"SQLite check complete: Exact duplicate found (Task #{exact_match[0]}). "
            f"Status set to 'DUPLICATE_FLAGGED'."
        )
    elif related_task:
        status = "OPEN"
        connect_detail = (
            f"SQLite check complete: No exact match, but related ticket detected "
            f"(Task #{related_task[0]}, {related_task[1]} shared tokens). Status set to 'OPEN'."
        )
    else:
        status = "OPEN"
        connect_detail = "SQLite check complete: No duplicate or related record found. Creating new 'OPEN' task."

    steps.append({
        "step": "02 Connect",
        "detail": connect_detail
    })

    # 03 Act
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur.execute(
        """
        INSERT INTO tasks (
            message, category, priority, department, sla_target,
            urgency_score, engine_mode, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (text, category, priority, department, sla_target, urgency_score, engine_mode, status, now)
    )
    task_id = cur.lastrowid
    conn.commit()
    conn.close()

    steps.append({
        "step": "03 Act",
        "detail": f"Persisted Task #{task_id} in SQLite, assigned to '{department}' with target SLA '{sla_target}'."
    })

    # 04 Prove
    steps.append({
        "step": "04 Prove",
        "detail": (
            f"Audit Proof -> TaskID=#{task_id} | Category={category} | Priority={priority} | "
            f"Urgency={urgency_score}/100 | SLA={sla_target} | Status={status} | Timestamp={now}"
        )
    })

    return {
        "task_id": task_id,
        "category": category,
        "priority": priority,
        "department": department,
        "sla_target": sla_target,
        "urgency_score": urgency_score,
        "engine_mode": engine_mode,
        "status": status,
        "created_at": now,
        "agent_steps": steps
    }


@app.post("/tasks/{task_id}/resolve")
def resolve_task(task_id: int):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect("tasks.db")
    cur = conn.cursor()
    cur.execute("SELECT id, department, priority FROM tasks WHERE id = ?", (task_id,))
    row = cur.fetchone()

    if not row:
        conn.close()
        return {"updated": False, "detail": f"Task #{task_id} not found."}

    cur.execute("UPDATE tasks SET status = 'RESOLVED' WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()

    return {
        "updated": True,
        "task_id": task_id,
        "status": "RESOLVED",
        "agent_steps": [
            {"step": "01 Reason", "detail": f"Selected resolution transition for Task #{task_id} (Priority: {row[2]})."},
            {"step": "02 Connect", "detail": f"Verified Task #{task_id} in SQLite (Department: {row[1]})."},
            {"step": "03 Act", "detail": f"Updated Task #{task_id} status to 'RESOLVED' in SQLite."},
            {"step": "04 Prove", "detail": f"Audit Proof -> TaskID=#{task_id} | Status=RESOLVED | ResolvedAt={now}"}
        ]
    }


@app.get("/tasks")
def list_tasks():
    conn = sqlite3.connect("tasks.db")
    cur = conn.cursor()
    cur.execute("""
        SELECT id, message, category, priority, department, sla_target, urgency_score, engine_mode, status, created_at
        FROM tasks ORDER BY id DESC
    """)
    rows = cur.fetchall()
    conn.close()
    return [
        {
            "id": r[0],
            "message": r[1],
            "category": r[2],
            "priority": r[3],
            "department": r[4],
            "sla_target": r[5],
            "urgency_score": r[6],
            "engine_mode": r[7],
            "status": r[8],
            "created_at": r[9]
        }
        for r in rows
    ]


@app.get("/", response_class=HTMLResponse)
def home():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()
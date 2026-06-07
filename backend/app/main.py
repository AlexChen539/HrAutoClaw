from __future__ import annotations

import json
from pathlib import Path

from fastapi import Body, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
FRONTEND_INDEX = BASE_DIR / "frontend" / "index.html"
STATE_FILE = BASE_DIR / "data" / "openclaw" / "output" / "state.json"

app = FastAPI(title="OpenClaw HR Ops Dashboard", version="0.5.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets", check_dir=False), name="assets")


@app.get("/")
def index():
    f = FRONTEND_DIST / "index.html"
    return FileResponse(f if f.exists() else FRONTEND_INDEX)


# ── 极简只读 API ─────────────────────────────────────────
@app.get("/api/openclaw/state")
def get_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text("utf-8"))
    return {"summary": {}, "candidates": []}


# ── Agent 调度入口 ───────────────────────────────────────
from backend.app.services.simulation import (
    simulate_status, simulate_step, simulate_reset,
    simulate_ff, simulate_goto, simulate_agent_flow,
    simulate_tencent_doc_agent_flow, simulate_validation_failure_demo, agent_definitions,
)


@app.get("/api/simulate/status")
def api_status():
    return simulate_status()


@app.post("/api/simulate/step")
def api_step(body: dict | None = Body(default=None)):
    payload = body or {}
    return simulate_step(payload.get("batch", 1))


@app.post("/api/simulate/reset")
def api_reset():
    return simulate_reset()


@app.post("/api/simulate/fast-forward")
def api_ff():
    return simulate_ff()


@app.post("/api/simulate/goto")
def api_goto(body: dict = Body(...)):
    return simulate_goto(body.get("target", "2026-06-30 17:00"))


@app.post("/api/simulate/agent-flow")
def api_agent_flow(body: dict | None = Body(default=None)):
    payload = body or {}
    return simulate_agent_flow(payload.get("action", "step"), payload.get("target"))


@app.post("/api/simulate/tencent-doc-agent-flow")
def api_tencent_doc_agent_flow(body: dict | None = Body(default=None)):
    payload = body or {}
    return simulate_tencent_doc_agent_flow(payload.get("file_id") or payload.get("url"))


@app.post("/api/simulate/validation-failure-demo")
def api_validation_failure_demo():
    return simulate_validation_failure_demo()


@app.get("/api/agents/status")
def api_agent_status():
    return agent_definitions()

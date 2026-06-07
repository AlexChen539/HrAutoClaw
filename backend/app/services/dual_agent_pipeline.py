from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[3]
SOURCE_FILE = BASE_DIR / "data" / "openclaw" / "local_source" / "recruitment_event_stream.json"
AGENT_DIR = BASE_DIR / "data" / "openclaw" / "agent_workspace"
OUTPUT_DIR = BASE_DIR / "data" / "openclaw" / "output"
RUNTIME_DIR = BASE_DIR / "data" / "openclaw" / "runtime"
STATE_DRAFT_FILE = AGENT_DIR / "state_draft.json"
PROPOSAL_FILE = AGENT_DIR / "candidate_state_proposal.json"
RAW_SNAPSHOT_FILE = AGENT_DIR / "raw_snapshot.json"
VALIDATION_FILE = AGENT_DIR / "validation_result.json"
CORRECTION_FILE = AGENT_DIR / "correction_request.json"
SYNC_LOG_FILE = AGENT_DIR / "sync_log.json"
CURSOR_FILE = RUNTIME_DIR / "agent_cursor.json"
STATUS_FILE = RUNTIME_DIR / "agent_status.json"
STATE_FILE = OUTPUT_DIR / "state.json"

DEMO_START = "2026-06-01 09:00"
DEMO_END = "2026-06-30 18:00"

ROUND_RULES: dict[str, list[tuple[str, int | None]]] = {
    "招聘运营专员": [("候选人录入", None), ("简历初筛", 60), ("一面", 70), ("HR面", 75), ("Offer沟通", None), ("月末结论", None)],
    "Python后端工程师": [("候选人录入", None), ("简历初筛", 65), ("笔试", 70), ("技术一面", 75), ("技术二面", 75), ("HR面", 75), ("Offer沟通", None), ("月末结论", None)],
    "产品经理": [("候选人录入", None), ("简历初筛", 60), ("作品集评估", 70), ("业务一面", 75), ("终面", 75), ("HR面", 75), ("Offer沟通", None), ("月末结论", None)],
}

DEPARTMENTS = {"招聘运营专员": "人力资源部", "Python后端工程师": "技术研发部", "产品经理": "产品与增长部"}

ROUND_ALIASES = {
    "初筛": "简历初筛", "简历筛选": "简历初筛", "简历评估": "简历初筛",
    "技术面": "技术一面", "技术初面": "技术一面", "架构面": "技术二面", "复面": "技术二面",
    "作品集": "作品集评估", "案例评估": "作品集评估", "业务面": "业务一面", "主管面": "业务一面",
    "负责人面": "终面", "总监面": "终面", "HR": "HR面", "HR沟通": "HR面",
    "Offer": "Offer沟通", "offer": "Offer沟通", "薪资沟通": "Offer沟通",
}
RESULT_ALIASES = {
    "pass": "通过", "PASS": "通过", "ok": "通过", "OK": "通过", "建议推进": "通过", "进入下一轮": "通过", "合格": "通过",
    "未通过": "淘汰", "不通过": "淘汰", "fail": "淘汰", "FAIL": "淘汰", "拒绝": "淘汰", "不匹配": "淘汰",
    "hold": "待定", "pending": "待定", "待复核": "待定", "待确认": "待定",
    "Offer": "已Offer", "offer": "已Offer", "录用": "已Offer", "接受Offer": "已Offer", "发放Offer": "已Offer",
}


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text("utf-8"))
    except json.JSONDecodeError:
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def update_agent_status(agent: str, status: str, detail: str = "") -> None:
    payload = read_json(STATUS_FILE, {})
    payload[agent] = {"status": status, "detail": detail, "updated_at": now()}
    write_json(STATUS_FILE, payload)


def event_time(event: dict[str, Any]) -> str:
    return str(event.get("event_time") or event.get("事件时间") or "")


def parse_time(value: str) -> datetime:
    return datetime.strptime(value[:16], "%Y-%m-%d %H:%M")


def round_name(raw: Any) -> str:
    text = str(raw or "候选人录入").strip()
    return ROUND_ALIASES.get(text, text or "候选人录入")


def score_value(raw: Any) -> float | None:
    if raw in (None, ""):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def min_score(job: str, rnd: str) -> int | None:
    for name, threshold in ROUND_RULES.get(job, []):
        if name == rnd:
            return threshold
    return None


def result_value(raw: Any, score: float | None, job: str, rnd: str) -> str:
    text = str(raw or "").strip()
    if text in {"新增", "通过", "淘汰", "待定", "已Offer"}:
        return text
    if text in RESULT_ALIASES:
        return RESULT_ALIASES[text]
    if score is not None:
        threshold = min_score(job, rnd)
        if threshold is not None:
            return "通过" if score >= threshold else "淘汰"
    return "新增" if rnd == "候选人录入" else "通过"


def candidate_key(c: dict[str, Any]) -> str:
    return str(c.get("candidate_key") or f"{c.get('phone')}::{c.get('job_name')}")


def app_key(c: dict[str, Any]) -> str:
    return f"{candidate_key(c)}::{c.get('job_name')}"


def load_source() -> dict[str, Any]:
    source = read_json(SOURCE_FILE, {})
    write_json(RAW_SNAPSHOT_FILE, {"read_at": now(), "source_file": str(SOURCE_FILE), "summary": {"candidates": len(source.get("candidates", [])), "events": len(source.get("events", []))}})
    return source


def cursor_base() -> dict[str, Any]:
    return read_json(CURSOR_FILE, {"mode": "dual_agent_demo", "mock_now": DEMO_START, "processed_event_keys": [], "last_action": "reset"})


def selected_events(source: dict[str, Any], action: str, target: str | None = None, batch_size: int = 1) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    events = sorted(source.get("events", []), key=event_time)
    cursor = cursor_base()
    processed = set(cursor.get("processed_event_keys", []))

    if action == "reset":
        cursor = {"mode": "dual_agent_demo", "mock_now": DEMO_START, "processed_event_keys": [], "last_action": action}
        return [], cursor
    if action == "fast-forward":
        processed = {str(e.get("event_key")) for e in events}
        cursor = {"mode": "dual_agent_demo", "mock_now": DEMO_END, "processed_event_keys": sorted(processed), "last_action": action}
        return events, cursor
    if action == "goto" and target:
        processed = {str(e.get("event_key")) for e in events if event_time(e) <= target}
        cursor = {"mode": "dual_agent_demo", "mock_now": target, "processed_event_keys": sorted(processed), "last_action": action}
        return [e for e in events if str(e.get("event_key")) in processed], cursor

    mock_now = cursor.get("mock_now", DEMO_START)
    safe_batch_size = max(1, min(int(batch_size or 1), 50))
    unprocessed_times = sorted({event_time(e) for e in events if str(e.get("event_key")) not in processed and event_time(e) >= mock_now})
    if unprocessed_times:
        selected_times = set(unprocessed_times[:safe_batch_size])
        next_time = unprocessed_times[min(safe_batch_size, len(unprocessed_times)) - 1]
        slice_events = [e for e in events if event_time(e) in selected_times]
        for e in slice_events:
            processed.add(str(e.get("event_key")))
        cursor = {"mode": "dual_agent_demo", "mock_now": next_time, "processed_event_keys": sorted(processed), "last_action": action}
    else:
        cursor = {**cursor, "last_action": action}
    selected = [e for e in events if str(e.get("event_key")) in processed]
    return selected, cursor


def build_state(source: dict[str, Any], events: list[dict[str, Any]], source_label: str) -> dict[str, Any]:
    candidates = source.get("candidates", [])
    by_key = {f"{c.get('phone')}::{c.get('job_name')}": c for c in candidates}
    events_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    normalized_events = []
    for event in events:
        job = str(event.get("job_name") or "")
        rnd = round_name(event.get("raw_round"))
        score = score_value(event.get("score"))
        result = result_value(event.get("raw_result"), score, job, rnd)
        normalized = {
            **event,
            "round_name": rnd,
            "result": result,
            "score": score,
            "event_time": event_time(event),
            "source": "local_json_agent_source",
        }
        normalized_events.append(normalized)
        events_by_key[f"{event.get('phone')}::{job}"].append(normalized)

    state_candidates = []
    for c in candidates:
        key = f"{c.get('phone')}::{c.get('job_name')}"
        app_events = sorted(events_by_key.get(key, []), key=event_time)
        latest = app_events[-1] if app_events else None
        if latest is None:
            state = "screening"
            current_round = "候选人录入"
            rejection_reason = None
        else:
            latest_result = latest.get("result")
            current_round = str(latest.get("round_name") or "候选人录入")
            if latest_result == "淘汰":
                state = "rejected"
                rejection_reason = latest.get("comment") or latest.get("event_text")
            elif latest_result == "待定":
                state = "pending"
                rejection_reason = None
            elif latest_result == "已Offer":
                state = "offer"
                rejection_reason = None
            else:
                state = "screening"
                rejection_reason = None
        scores = [float(e["score"]) for e in app_events if e.get("score") is not None]
        if scores:
            weighted_total = round(sum((idx + 1) * score for idx, score in enumerate(scores)) / sum(range(1, len(scores) + 1)), 1)
        else:
            weighted_total = {"screening": 70, "pending": 65, "rejected": 40, "offer": 88}.get(state, 70)
        recommendation = "strong_hire" if state == "offer" or weighted_total >= 85 else "no_hire" if state == "rejected" else "hold" if state == "pending" else "hire"
        state_candidates.append({
            "candidate_key": candidate_key(c),
            "application_key": app_key(c),
            "name": c.get("name", ""),
            "phone": c.get("phone", ""),
            "email": c.get("email"),
            "age": c.get("age"),
            "education": c.get("education"),
            "school": c.get("school"),
            "job_name": c.get("job_name", ""),
            "role_title": c.get("job_name", ""),
            "years": c.get("years", 0),
            "skills": c.get("skills", []),
            "source": c.get("source_label", "local_json"),
            "source_label": c.get("source_label", "local_json"),
            "hometown": c.get("hometown"),
            "department": c.get("department") or DEPARTMENTS.get(c.get("job_name", "")),
            "state": state,
            "current_round": current_round,
            "rejection_reason": rejection_reason,
            "scorecard": {"weighted_total": weighted_total, "recommendation": recommendation},
            "history": [{"to": e.get("round_name"), "reason": e.get("result"), "ts": e.get("event_time")} for e in app_events],
        })

    summary = {
        "total_candidates": len(state_candidates),
        "states": {"screening": 0, "offer": 0, "pending": 0, "rejected": 0, **dict(Counter(c["state"] for c in state_candidates))},
        "roles": dict(Counter(c["role_title"] for c in state_candidates)),
        "rounds": dict(Counter(c["current_round"] for c in state_candidates)),
        "sources": dict(Counter(c.get("source_label") or "未填写" for c in state_candidates)),
        "education": dict(Counter(c.get("education") or "未填写" for c in state_candidates)),
        "age_bands": dict(Counter(age_band(c.get("age")) for c in state_candidates)),
        "hometowns": dict(Counter(c.get("hometown") or "未填写" for c in state_candidates)),
        "departments": dict(Counter(c.get("department") or "未填写" for c in state_candidates)),
    }
    return {"generated_at": now(), "source": source_label, "summary": summary, "candidates": state_candidates, "events": normalized_events, "sync_log": []}


def age_band(age: Any) -> str:
    try:
        value = int(age)
    except (TypeError, ValueError):
        return "未填写"
    if value <= 24:
        return "24岁及以下"
    if value <= 29:
        return "25-29岁"
    if value <= 34:
        return "30-34岁"
    if value <= 39:
        return "35-39岁"
    return "40岁及以上"


def state_agent_run(action: str = "step", target: str | None = None, batch_size: int = 1) -> dict[str, Any]:
    update_agent_status("state_agent", "running", f"action={action} batch={batch_size}")
    source = load_source()
    events, cursor = selected_events(source, action, target, batch_size)
    write_json(CURSOR_FILE, cursor)
    state = build_state(source, events, "state_agent_local_json_draft")
    proposal = {"generated_at": now(), "agent": "state-agent", "action": action, "target": target, "batch_size": batch_size, "cursor": cursor, "draft_file": str(STATE_DRAFT_FILE), "summary": state["summary"]}
    write_json(PROPOSAL_FILE, proposal)
    write_json(STATE_DRAFT_FILE, state)
    update_agent_status("state_agent", "completed", f"draft candidates={state['summary']['total_candidates']} events={len(events)}")
    return proposal


def validation_agent_run() -> dict[str, Any]:
    update_agent_status("validation_agent", "running", "validating state_draft.json")
    draft = read_json(STATE_DRAFT_FILE, {})
    errors = []
    warnings = []
    candidates = draft.get("candidates", [])
    summary = draft.get("summary", {})
    states = summary.get("states", {})
    if not candidates:
        errors.append("state_draft has no candidates")
    if summary.get("total_candidates") != len(candidates):
        errors.append("summary.total_candidates mismatch")
    if states and sum(states.values()) != len(candidates):
        errors.append("summary.states count mismatch")
    required = {"name", "age", "education", "role_title", "current_round", "state", "scorecard", "history"}
    for c in candidates:
        missing = [field for field in required if field not in c]
        if missing:
            errors.append(f"{c.get('name','?')} missing fields: {missing}")
        if c.get("state") not in {"screening", "pending", "rejected", "offer"}:
            errors.append(f"{c.get('name','?')} invalid state {c.get('state')}")
        if not c.get("phone") and not c.get("email"):
            warnings.append(f"{c.get('name','?')} has no contact")
    result = {"generated_at": now(), "agent": "validation-agent", "passed": not errors, "errors": errors, "warnings": warnings, "summary": {"total": len(candidates), "issues": len(errors)}}
    write_json(VALIDATION_FILE, result)
    if errors:
        write_json(CORRECTION_FILE, {"generated_at": now(), "errors": errors, "target": str(STATE_DRAFT_FILE)})
        update_agent_status("validation_agent", "failed", f"errors={len(errors)}")
    else:
        promoted = {**draft, "source": "dual_agent_validated_local_json", "validation": {"passed": True, "validation_file": str(VALIDATION_FILE)}}
        write_json(STATE_FILE, promoted)
        update_agent_status("validation_agent", "completed", "draft promoted to output/state.json")
    return result


def run_once(action: str = "step", target: str | None = None, batch_size: int = 1) -> dict[str, Any]:
    log = read_json(SYNC_LOG_FILE, [])
    try:
        proposal = state_agent_run(action, target, batch_size)
        validation = validation_agent_run()
        outcome = "promoted" if validation.get("passed") else "rejected"
    except Exception as exc:
        update_agent_status("state_agent", "error", str(exc))
        validation = {"passed": False, "errors": [str(exc)]}
        proposal = {}
        outcome = "error"
    entry = {"ts": now(), "action": action, "target": target, "batch_size": batch_size, "outcome": outcome, "proposal": proposal, "validation": validation}
    log.append(entry)
    write_json(SYNC_LOG_FILE, log[-200:])
    return entry

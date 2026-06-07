from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[3]
INPUT_DIR = BASE_DIR / "data" / "openclaw" / "input"
OUTPUT_DIR = BASE_DIR / "data" / "openclaw" / "output"
RUNTIME_DIR = BASE_DIR / "data" / "openclaw" / "runtime"
VALIDATION_DIR = BASE_DIR / "data" / "openclaw" / "validation"

CANDIDATES_FILE = INPUT_DIR / "candidates.json"
EVENTS_FILE = INPUT_DIR / "timeline_events.json"
RULES_FILE = INPUT_DIR / "job_rules.json"
CURSOR_FILE = RUNTIME_DIR / "tencent_doc_cursor.json"
VALIDATION_FILE = VALIDATION_DIR / "latest.json"
REJECTED_ROWS_FILE = VALIDATION_DIR / "rejected_rows.json"

END_TIME = "2026-06-30 17:00"
DEFAULT_START = "2026-06-01 09:00"
VALID_RESULTS = {"新增", "通过", "淘汰", "待定", "已Offer"}
ROUND_ALIASES = {
    "初筛": "简历初筛",
    "简历筛选": "简历初筛",
    "技术面": "技术一面",
    "技术一面": "技术一面",
    "技术二面": "技术二面",
    "业务面": "业务一面",
    "offer": "Offer沟通",
    "Offer": "Offer沟通",
}
RESULT_ALIASES = {
    "已通过": "通过",
    "pass": "通过",
    "通过": "通过",
    "拒绝": "淘汰",
    "未通过": "淘汰",
    "淘汰": "淘汰",
    "录用": "已Offer",
    "offer": "已Offer",
    "Offer": "已Offer",
    "待定": "待定",
    "新增": "新增",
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


def parse_agent_payload(raw: dict[str, Any] | str | None) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        if isinstance(raw.get("candidates"), list) or isinstance(raw.get("events"), list):
            return raw
        for key in ("payload", "data", "result"):
            nested = raw.get(key)
            if isinstance(nested, dict) and (isinstance(nested.get("candidates"), list) or isinstance(nested.get("events"), list)):
                return nested
        for key in ("raw", "stdout", "output"):
            found = parse_agent_payload(raw.get(key))
            if found:
                return found
        return None
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        return parse_agent_payload(json.loads(text))
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return parse_agent_payload(json.loads(text[start:end + 1]))
        except json.JSONDecodeError:
            return None
    return None


def _num(value: Any, default: int | None = 0) -> int | None:
    if value in (None, ""):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    match = re.search(r"\d+", str(value))
    return int(match.group()) if match else default


def _list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if value in (None, ""):
        return []
    return [item.strip() for item in re.split(r"[,，、/|]", str(value)) if item.strip()]


def _time(value: Any, fallback: str = DEFAULT_START) -> str:
    if not value:
        return fallback
    text = str(value).strip().replace("/", "-")
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text):
        return text[:16]
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        return f"{text} 09:00"
    return fallback


def _round(value: Any) -> str:
    text = str(value or "候选人录入").strip()
    return ROUND_ALIASES.get(text, text or "候选人录入")


def _result(value: Any) -> str:
    text = str(value or "新增").strip()
    return RESULT_ALIASES.get(text, text if text in VALID_RESULTS else "新增")


def normalize_candidate(raw: dict[str, Any], index: int, invalid: list[dict[str, Any]]) -> dict[str, Any] | None:
    name = str(raw.get("name") or raw.get("姓名") or raw.get("候选人姓名") or "").strip()
    phone = str(raw.get("phone") or raw.get("手机号") or "").strip()
    email = str(raw.get("email") or raw.get("邮箱") or "").strip()
    job_name = str(raw.get("job_name") or raw.get("role_title") or raw.get("应聘岗位") or "").strip()
    if not name or not job_name or (not phone and not email):
        invalid.append({"type": "candidate", "reason": "missing required identity fields", "row": raw})
        return None

    candidate_key = str(raw.get("candidate_key") or raw.get("candidate_id") or f"CAND-{index:04d}")
    app_key = str(raw.get("application_key") or f"{candidate_key}::{job_name}")
    updated = _time(raw.get("source_updated_at") or raw.get("updated_at") or raw.get("更新时间") or raw.get("created_at"))
    created = _time(raw.get("created_at") or raw.get("提交时间") or updated)
    return {
        "candidate_key": candidate_key,
        "application_key": app_key,
        "name": name,
        "phone": phone,
        "email": email or None,
        "age": _num(raw.get("age") or raw.get("年龄"), None),
        "education": raw.get("education") or raw.get("学历"),
        "school": raw.get("school") or raw.get("毕业院校"),
        "job_name": job_name,
        "role_title": str(raw.get("role_title") or job_name),
        "years": _num(raw.get("years") or raw.get("工作年限"), 0) or 0,
        "skills": _list(raw.get("skills") or raw.get("关键技能")),
        "source_channel": raw.get("source_channel") or raw.get("source_label") or raw.get("候选人来源") or "腾讯文档",
        "source_label": raw.get("source_label") or raw.get("source_channel") or raw.get("候选人来源") or "腾讯文档",
        "owner": raw.get("owner") or raw.get("HR姓名") or raw.get("负责人") or "",
        "created_at": created,
        "source_updated_at": updated,
        "notes": raw.get("notes") or raw.get("备注") or "",
        "source_hr_list": _list(raw.get("source_hr_list") or raw.get("source_hr") or raw.get("owner")),
        "dedupe_key": str(raw.get("dedupe_key") or f"{phone or email}::{job_name}"),
    }


def normalize_event(raw: dict[str, Any], candidates: dict[str, dict[str, Any]], index: int, invalid: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidate_key = str(raw.get("candidate_key") or raw.get("candidate_id") or "")
    app_key = str(raw.get("application_key") or "")
    candidate = candidates.get(candidate_key) or next((c for c in candidates.values() if c["application_key"] == app_key), None)
    if candidate is None:
        invalid.append({"type": "event", "reason": "orphan event candidate", "row": raw})
        return None
    event_time = _time(raw.get("event_time") or raw.get("mock_created_at") or raw.get("事件时间") or raw.get("更新时间"), candidate["created_at"])
    result = _result(raw.get("result") or raw.get("处理结果"))
    return {
        "event_key": str(raw.get("event_key") or raw.get("事件编号") or f"evt_{index:04d}"),
        "candidate_key": candidate["candidate_key"],
        "application_key": candidate["application_key"],
        "name": str(raw.get("name") or candidate["name"]),
        "phone": str(raw.get("phone") or candidate["phone"]),
        "job_name": str(raw.get("job_name") or candidate["job_name"]),
        "mock_created_at": event_time,
        "event_time": event_time,
        "round_name": _round(raw.get("round_name") or raw.get("轮次名称")),
        "result": result,
        "score": _num(raw.get("score") or raw.get("评分"), None),
        "handler": raw.get("handler") or raw.get("operator") or candidate.get("owner") or "",
        "operator": raw.get("operator") or raw.get("handler") or candidate.get("owner") or "",
        "comment": raw.get("comment") or raw.get("备注") or "",
        "source": raw.get("source") or "tencent_doc",
        "source_updated_at": event_time,
        "is_valid": bool(raw.get("is_valid", True)),
        "source_sheet": raw.get("source_sheet") or "",
    }


def guard_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not payload:
        return {"status": "no_payload", "used_agent_payload": False}
    invalid: list[dict[str, Any]] = []
    candidates = [
        c for i, raw in enumerate(payload.get("candidates") or [], 1)
        if (c := normalize_candidate(raw, i, invalid)) is not None
    ]
    candidate_map = {c["candidate_key"]: c for c in candidates}
    events = [
        e for i, raw in enumerate(payload.get("events") or [], 1)
        if (e := normalize_event(raw, candidate_map, i, invalid)) is not None
    ]
    rules = payload.get("rules") if isinstance(payload.get("rules"), list) else read_json(RULES_FILE, [])
    if candidates:
        write_json(CANDIDATES_FILE, candidates)
    if events:
        write_json(EVENTS_FILE, events)
    if rules:
        write_json(RULES_FILE, rules)
    report = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "validation_status": "passed" if not invalid else "partial_pass",
        "used_agent_payload": True,
        "valid_candidates": len(candidates),
        "valid_events": len(events),
        "invalid_rows": len(invalid),
        "errors": invalid[:50],
    }
    write_json(VALIDATION_FILE, report)
    write_json(REJECTED_ROWS_FILE, invalid)
    return report


def _event_time(event: dict[str, Any]) -> str:
    return str(event.get("mock_created_at") or event.get("event_time") or "")


def _event_key(event: dict[str, Any]) -> str:
    return str(event.get("event_key") or "")


def rebuild_state_from_cursor(source: str = "agent_payload_guard") -> dict[str, Any]:
    from backend.app.services.recruitment_state import build_state_from_inputs

    cursor = read_json(CURSOR_FILE, {})
    allowed = [str(item) for item in cursor.get("processed_event_ids", [])]
    return build_state_from_inputs(allowed_event_ids=allowed, source=source)


def _cursor_base() -> dict[str, Any]:
    return read_json(CURSOR_FILE, {"mock_now": DEFAULT_START, "step_days": 2, "processed_event_ids": []})


def sync_step() -> dict[str, Any]:
    cursor = _cursor_base()
    events = read_json(EVENTS_FILE, [])
    mock_now = cursor.get("mock_now", DEFAULT_START)
    processed = {str(item) for item in cursor.get("processed_event_ids", [])}
    new_events = [event for event in events if _event_time(event) <= mock_now and _event_key(event) not in processed]
    for event in new_events:
        processed.add(_event_key(event))
    step_days = int(cursor.get("step_days", 2))
    if mock_now < END_TIME:
        next_time = min(datetime.strptime(mock_now, "%Y-%m-%d %H:%M") + timedelta(days=step_days), datetime(2026, 6, 30, 17, 0))
        mock_now_next = next_time.strftime("%Y-%m-%d %H:%M")
    else:
        mock_now_next = mock_now
    cursor.update({"mock_now": mock_now_next, "processed_event_ids": sorted(processed), "last_run_at": datetime.now().isoformat(timespec="seconds")})
    write_json(CURSOR_FILE, cursor)
    state = rebuild_state_from_cursor()
    return {"status": "ok", "mock_now": mock_now, "mock_now_next": mock_now_next, "new_events_processed": len(new_events), "total_processed": len(processed), "total_events": len(events), "summary": state.get("summary", {})}


def reset() -> dict[str, Any]:
    events = read_json(EVENTS_FILE, [])
    processed = [_event_key(event) for event in events if _event_time(event) <= DEFAULT_START and _event_key(event)]
    cursor = {"mock_now": DEFAULT_START, "step_days": 2, "processed_event_ids": sorted(set(processed)), "last_run_at": datetime.now().isoformat(timespec="seconds")}
    write_json(CURSOR_FILE, cursor)
    state = rebuild_state_from_cursor()
    return {"status": "reset", "mock_now": DEFAULT_START, "events_in_state": len(processed), "summary": state.get("summary", {})}


def fast_forward() -> dict[str, Any]:
    events = read_json(EVENTS_FILE, [])
    processed = sorted({_event_key(event) for event in events if _event_key(event)})
    cursor = {"mock_now": END_TIME, "step_days": 2, "processed_event_ids": processed, "last_run_at": datetime.now().isoformat(timespec="seconds")}
    write_json(CURSOR_FILE, cursor)
    state = rebuild_state_from_cursor()
    return {"status": "fast_forward", "mock_now": END_TIME, "events_in_state": len(processed), "summary": state.get("summary", {})}


def goto(target_date: str) -> dict[str, Any]:
    events = read_json(EVENTS_FILE, [])
    processed = sorted({_event_key(event) for event in events if _event_key(event) and _event_time(event) <= target_date})
    cursor = {"mock_now": target_date, "step_days": 2, "processed_event_ids": processed, "last_run_at": datetime.now().isoformat(timespec="seconds")}
    write_json(CURSOR_FILE, cursor)
    state = rebuild_state_from_cursor()
    return {"status": "goto", "mock_now": target_date, "events_in_state": len(processed), "summary": state.get("summary", {})}


def status() -> dict[str, Any]:
    cursor = _cursor_base()
    state = read_json(OUTPUT_DIR / "state.json", {"summary": {}, "candidates": []})
    events = read_json(EVENTS_FILE, [])
    processed = set(str(item) for item in cursor.get("processed_event_ids", []))
    return {
        "mock_now": cursor.get("mock_now", DEFAULT_START),
        "summary": state.get("summary", {}),
        "processed_events": len(processed),
        "total_events": len(events),
        "candidates_count": state.get("summary", {}).get("total_candidates", 0),
        "is_done": cursor.get("mock_now") >= END_TIME,
        "validation": read_json(VALIDATION_FILE, {}),
        "pipeline": {"data_agent": "agent_primary", "python_guard": "fallback_ready"},
    }


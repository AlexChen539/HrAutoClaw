from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[3]
INPUT_DIR = BASE_DIR / "data" / "openclaw" / "input"
OUTPUT_DIR = BASE_DIR / "data" / "openclaw" / "output"
CANDIDATES_FILE = INPUT_DIR / "candidates.json"
EVENTS_FILE = INPUT_DIR / "timeline_events.json"
RULES_FILE = INPUT_DIR / "job_rules.json"
STATE_FILE = OUTPUT_DIR / "state.json"


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def event_time(event: dict[str, Any]) -> str:
    return str(event.get("event_time") or event.get("事件发生时间") or event.get("mock_created_at") or "")


def event_round(event: dict[str, Any]) -> str:
    return str(event.get("round_name") or event.get("轮次名称") or "候选人录入")


def event_result(event: dict[str, Any]) -> str:
    value = str(event.get("result") or event.get("处理结果") or "新增")
    try:
        score = float(value)
        return "淘汰" if score < 60 else "通过"
    except (TypeError, ValueError):
        return value


def event_comment(event: dict[str, Any]) -> str:
    return str(event.get("comment") or event.get("备注") or "")


def event_score(event: dict[str, Any]) -> float | None:
    value = event.get("score", event.get("评分"))
    if value in (None, ""):
        value = event.get("result", event.get("处理结果"))
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_valid_event(event: dict[str, Any]) -> bool:
    value = event.get("is_valid", event.get("是否有效", True))
    if isinstance(value, bool):
        return value
    return str(value).strip() not in {"否", "false", "False", "0"}


def candidate_key(candidate: dict[str, Any]) -> str:
    return str(candidate.get("application_key") or f"{candidate.get('candidate_key') or candidate.get('候选人编号')}::{candidate.get('job_name') or candidate.get('应聘岗位')}")


def normalize_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    skills = candidate.get("skills")
    if skills is None:
        raw_skills = str(candidate.get("关键技能") or "")
        skills = [item for item in raw_skills.replace("/", "、").split("、") if item]
    return {
        "candidate_key": str(candidate.get("candidate_key") or candidate.get("候选人编号") or candidate.get("phone") or candidate.get("手机号")),
        "application_key": candidate_key(candidate),
        "name": str(candidate.get("name") or candidate.get("姓名") or ""),
        "phone": str(candidate.get("phone") or candidate.get("手机号") or ""),
        "age": candidate.get("age") or candidate.get("年龄"),
        "education": candidate.get("education") or candidate.get("学历"),
        "school": candidate.get("school") or candidate.get("学校"),
        "email": candidate.get("email") or candidate.get("邮箱"),
        "job_name": str(candidate.get("job_name") or candidate.get("应聘岗位") or ""),
        "role_title": str(candidate.get("role_title") or candidate.get("job_name") or candidate.get("应聘岗位") or ""),
        "years": candidate.get("years") or candidate.get("工作年限") or 0,
        "skills": skills or [],
        "source_channel": candidate.get("source_channel") or candidate.get("来源渠道"),
        "source_label": candidate.get("source_label") or candidate.get("source_channel") or candidate.get("来源渠道"),
        "owner": candidate.get("owner") or candidate.get("负责人"),
        "created_at": candidate.get("created_at") or candidate.get("候选人创建时间"),
        "source_updated_at": candidate.get("source_updated_at") or candidate.get("候选人更新时间"),
        "notes": candidate.get("notes") or candidate.get("备注"),
    }


def state_from_latest_event(latest: dict[str, Any] | None) -> tuple[str, str, str | None]:
    if latest is None:
        return "screening", "待补充资料", None
    result = event_result(latest)
    round_name = event_round(latest)
    comment = event_comment(latest)
    if result == "淘汰":
        return "rejected", "暂不推进", comment or "该轮次未通过"
    if result in {"已Offer", "Offer"} or (round_name in {"Offer沟通", "月末结论"} and result == "通过"):
        return "offer", "Offer 已确认", None
    if result == "待定":
        return "pending", "待复核", None
    return "screening", "继续推进", None


def build_state_from_inputs(
    allowed_event_ids: set[str] | list[str] | None = None,
    source: str = "backend_standard_input_compute",
) -> dict[str, Any]:
    raw_candidates = read_json(CANDIDATES_FILE, [])
    raw_events = [event for event in read_json(EVENTS_FILE, []) if is_valid_event(event)]
    if allowed_event_ids is not None:
        allowed = {str(event_id) for event_id in allowed_event_ids}
        raw_events = [event for event in raw_events if str(event.get("event_key") or event.get("事件编号")) in allowed]
    rules = read_json(RULES_FILE, [])

    candidates = [normalize_candidate(candidate) for candidate in raw_candidates]
    app_keys = {candidate["application_key"] for candidate in candidates}
    app_by_candidate_key = {candidate["candidate_key"]: candidate["application_key"] for candidate in candidates}
    events_by_app: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in raw_events:
        app_key = str(event.get("application_key") or "")
        if app_key not in app_keys:
            event_candidate_key = str(event.get("candidate_key") or event.get("候选人编号") or "")
            app_key = app_by_candidate_key.get(event_candidate_key, app_key)
        if not app_key:
            app_key = f"{event.get('candidate_key') or event.get('候选人编号')}::{event.get('job_name') or event.get('应聘岗位')}"
        events_by_app[app_key].append(event)

    current_candidates: list[dict[str, Any]] = []
    for candidate in candidates:
        app_events = sorted(events_by_app.get(candidate["application_key"], []), key=event_time)
        latest = app_events[-1] if app_events else None
        state, recommendation, rejection_reason = state_from_latest_event(latest)
        scores = [score for score in (event_score(event) for event in app_events) if score is not None]
        weighted_total = round(sum(scores) / len(scores), 1) if scores else 0
        current_candidates.append({
            **candidate,
            "state": state,
            "current_round": event_round(latest) if latest else "候选人录入",
            "scorecard": {
                "weighted_total": weighted_total,
                "recommendation": recommendation,
            },
            "history": [
                {"to": event_round(event), "reason": event_comment(event), "ts": event_time(event)}
                for event in app_events
            ],
            "timeline": app_events,
            "rejection_reason": rejection_reason,
        })

    states = Counter(candidate["state"] for candidate in current_candidates)
    roles = Counter(candidate["role_title"] for candidate in current_candidates)
    rounds = Counter(candidate["current_round"] for candidate in current_candidates)
    state = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": source,
        "summary": {
            "total_candidates": len(current_candidates),
            "states": {"screening": 0, "offer": 0, "pending": 0, "rejected": 0, **dict(states)},
            "roles": dict(roles),
            "rounds": dict(rounds),
            "rules": len(rules),
        },
        "candidates": current_candidates,
        "events": raw_events,
    }
    write_json(STATE_FILE, state)
    return state


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        return read_json(STATE_FILE, {})
    return build_state_from_inputs()

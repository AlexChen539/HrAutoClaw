#!/usr/bin/env python3
"""Build state.json from master CSVs. Reads 候选人基础表.csv + 流程事件表.csv,
fills in missing fields (age/education/school/years/skills), processes all events,
and writes state.json per Dashboard Contract."""

import csv, json, random, sys
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[0]  # data/openclaw
MASTER_DIR = BASE_DIR / "master_tables"
OUTPUT_DIR = BASE_DIR / "output"
INPUT_DIR = BASE_DIR / "input"
RUNTIME_DIR = BASE_DIR / "runtime"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
INPUT_DIR.mkdir(parents=True, exist_ok=True)

# ── Read candidates from master CSV ──
candidates = []
cand_csv_path = MASTER_DIR / "候选人基础表.csv"
with cand_csv_path.open("r", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    for row in reader:
        candidates.append(OrderedDict([
            ("candidate_key", row.get("候选人编号", "").strip()),
            ("application_key", f"{row.get('候选人编号','').strip()}::{row.get('应聘岗位','').strip()}"),
            ("name", row.get("姓名", "").strip()),
            ("phone", row.get("手机号", "").strip()),
            ("email", row.get("邮箱", "").strip()),
            ("source_channel", row.get("来源渠道", "").strip()),
            ("owner", row.get("负责人", "").strip()),
            ("created_at", row.get("录入时间", "").strip()),
            ("job_name", row.get("应聘岗位", "").strip().replace("  ", " ")),
            ("role_title", row.get("应聘岗位", "").strip().replace("  ", " ")),
            ("notes", row.get("备注", "").strip()),
        ]))

print(f"[build] Loaded {len(candidates)} candidates from master CSV", file=sys.stderr)

# ── Fill missing fields with deterministic defaults ──
rng = random.Random(20260606)
JOB_DEFAULTS = {
    "招聘运营专员": {"age": 26, "education": "本科", "school": "上海大学", "years": 4, "skills": ["HR", "Excel", "招聘"]},
    "Python后端工程师": {"age": 29, "education": "本科", "school": "南京大学", "years": 6, "skills": ["Python", "MySQL", "Redis"]},
    "Python 后端工程师": {"age": 29, "education": "本科", "school": "南京大学", "years": 6, "skills": ["Python", "MySQL", "Redis"]},
    "产品经理": {"age": 27, "education": "本科", "school": "武汉大学", "years": 5, "skills": ["Axure", "PRD", "数据分析"]},
}

for c in candidates:
    jn = c["job_name"]
    defaults = JOB_DEFAULTS.get(jn, {"age": 28, "education": "本科", "school": "大学", "years": 5, "skills": []})
    c["age"] = defaults["age"]
    c["education"] = defaults["education"]
    c["school"] = defaults["school"]
    c["years"] = defaults["years"]
    c["skills"] = list(defaults["skills"])
    c["source_label"] = c["source_channel"]
    c["source"] = c["source_channel"]

# ── Read events from master CSV ──
events = []
evt_csv_path = MASTER_DIR / "流程事件表.csv"
with evt_csv_path.open("r", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    for row in reader:
        score_raw = row.get("评分", "").strip()
        try:
            score = int(float(score_raw)) if score_raw else None
        except (ValueError, TypeError):
            score = None
        events.append(OrderedDict([
            ("event_key", row.get("事件编号", "").strip()),
            ("candidate_key", row.get("候选人编号", "").strip()),
            ("application_key", f"{row.get('候选人编号','').strip()}::{row.get('应聘岗位','').strip()}"),
            ("name", row.get("姓名", "").strip()),
            ("phone", row.get("手机号", "").strip()),
            ("job_name", row.get("应聘岗位", "").strip().replace("  ", " ")),
            ("mock_created_at", row.get("事件时间", "").strip()),
            ("event_time", row.get("事件时间", "").strip()),
            ("round_name", row.get("轮次名称", "").strip()),
            ("result", row.get("处理结果", "").strip()),
            ("score", score),
            ("handler", row.get("处理人", "").strip()),
            ("operator", row.get("处理人", "").strip()),
            ("comment", ""),
            ("source", "tencent_doc"),
        ]))

print(f"[build] Loaded {len(events)} events from master CSV", file=sys.stderr)

# ── Write local JSON cache ──
_write_json = lambda p, d: (p.parent.mkdir(parents=True, exist_ok=True), p.write_text(json.dumps(d, ensure_ascii=False, indent=2), "utf-8"))
_write_json(INPUT_DIR / "candidates.json", candidates)
_write_json(INPUT_DIR / "timeline_events.json", events)

# ── Build state ──
app_by_candidate_key = {c["candidate_key"]: c["application_key"] for c in candidates}
app_keys = {c["application_key"] for c in candidates}
events_by_app = defaultdict(list)
for e in events:
    app_key = str(e.get("application_key", ""))
    if app_key not in app_keys:
        app_key = app_by_candidate_key.get(str(e.get("candidate_key", "")), app_key)
    events_by_app[app_key].append(e)

current = []
state_counts = Counter()
role_counts = Counter()
round_counts = Counter()

for c in candidates:
    app_events = sorted(
        events_by_app.get(c["application_key"], []),
        key=lambda x: x.get("event_time") or x.get("mock_created_at") or ""
    )
    last = app_events[-1] if app_events else None

    if last:
        result_val = str(last.get("result", ""))
        try:
            numeric_result_score = int(float(result_val))
            result_val = "淘汰" if numeric_result_score < 60 else "通过"
        except (ValueError, TypeError):
            pass
        if result_val in ("淘汰", "fail"):
            state = "rejected"
        elif result_val in ("已Offer", "Offer"):
            state = "offer"
        elif result_val == "待定":
            state = "pending"
        else:
            state = "screening"
        current_round = last.get("round_name", "")
    else:
        state = "screening"
        current_round = "候选人录入"

    state_counts[state] += 1
    role_counts.get(c.get("role_title", c.get("job_name", "")), 0) and None or role_counts.update({c.get("role_title", c.get("job_name", "")): 1})
    # Count properly:
    del role_counts
    role_counts = Counter()
    for cn in candidates:
        role_counts[cn.get("role_title", cn.get("job_name", ""))] += 1
    # Now add count for this specific one
    round_counts[current_round] = round_counts.get(current_round, 0) + 1

# Reset and do proper counting
state_counts = Counter()
role_counts = Counter()
round_counts = Counter()

for c in candidates:
    app_events = sorted(
        events_by_app.get(c["application_key"], []),
        key=lambda x: x.get("event_time") or x.get("mock_created_at") or ""
    )
    last = app_events[-1] if app_events else None

    if last:
        result_val = str(last.get("result", ""))
        try:
            numeric_result_score = int(float(result_val))
            result_val = "淘汰" if numeric_result_score < 60 else "通过"
        except (ValueError, TypeError):
            pass
        if result_val == "淘汰":
            state = "rejected"
        elif result_val in ("已Offer", "Offer"):
            state = "offer"
        elif result_val == "待定":
            state = "pending"
        else:
            state = "screening"
        current_round = last.get("round_name", "")
    else:
        state = "screening"
        current_round = "候选人录入"

    state_counts[state] += 1
    role_counts[c.get("role_title", c.get("job_name", ""))] += 1
    round_counts[current_round] += 1

    # Scorecard
    last_score = None
    if last:
        try:
            last_score = int(last.get("score") or 0)
        except (ValueError, TypeError):
            last_score = 0
    if state == "rejected":
        weighted_total = last_score if last_score and last_score > 0 else 40
        rec = "no_hire"
    elif state == "offer":
        weighted_total = last_score if last_score else 85
        rec = "strong_hire"
    elif last_score:
        weighted_total = min(100, last_score)
        rec = "strong_hire" if last_score >= 78 else ("hire" if last_score >= 66 else "no_hire")
    else:
        weighted_total = 70
        rec = "hire"

    current.append({
        "candidate_key": c.get("candidate_key", ""),
        "application_key": c.get("application_key", ""),
        "name": c.get("name", ""),
        "phone": c.get("phone", ""),
        "email": c.get("email", ""),
        "age": c.get("age"),
        "education": c.get("education", ""),
        "school": c.get("school", ""),
        "years": c.get("years", 0),
        "skills": c.get("skills", []),
        "source": c.get("source_channel", ""),
        "source_label": c.get("source_label", c.get("source_channel", "")),
        "job_name": c.get("job_name", ""),
        "role_title": c.get("role_title", c.get("job_name", "")),
        "state": state,
        "current_round": current_round,
        "rejection_reason": last.get("comment") if last and last.get("result") == "淘汰" else None,
        "scorecard": {"weighted_total": min(100, weighted_total or 40), "recommendation": rec},
        "history": [{"to": e.get("round_name", ""), "reason": e.get("result", e.get("comment", "")),
                     "ts": e.get("event_time", "") or e.get("mock_created_at", "")}
                    for e in app_events],
    })

all_rounds_keys = ["候选人录入", "简历初筛", "笔试", "一面", "技术一面", "技术二面",
                   "作品集评估", "业务一面", "终面", "HR面", "Offer沟通", "月末结论"]

state = {
    "generated_at": datetime.now().isoformat(timespec="seconds"),
    "source": "agent_pipeline",
    "master_file_id": "DZFFXVmdTZ0JmQ2di",
    "summary": {
        "total_candidates": len(current),
        "states": {"screening": state_counts.get("screening", 0),
                   "offer": state_counts.get("offer", 0),
                   "pending": state_counts.get("pending", 0),
                   "rejected": state_counts.get("rejected", 0)},
        "roles": dict(role_counts),
        "rounds": {r: round_counts.get(r, 0) for r in all_rounds_keys},
    },
    "candidates": current,
    "events": events,
}

_write_json(OUTPUT_DIR / "state.json", state)

# ── Write cursor file ──
cursor = {"mock_now": "2026-06-30 17:00", "step_days": 2,
          "processed_event_ids": [e["event_key"] for e in events]}
_write_json(RUNTIME_DIR / "tencent_doc_cursor.json", cursor)

print(f"\n[build] ✅ state.json written:", file=sys.stderr)
print(f"       Candidates: {len(current)}", file=sys.stderr)
print(f"       Events: {len(events)}", file=sys.stderr)
print(f"       States: {dict(state_counts)}", file=sys.stderr)
print(f"       Roles: {dict(role_counts)}", file=sys.stderr)

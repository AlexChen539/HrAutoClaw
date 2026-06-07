#!/usr/bin/env python3
"""
Data Agent step processing script.
Reads master CSVs (Agent artifacts from previous Tencent Docs sync),
applies recruitment-pipeline-def skill rules, writes state.json.
"""
import csv, json, sys
from collections import OrderedDict, defaultdict, Counter
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent  # data/openclaw/
OUTPUT = BASE / "output"
RUNTIME = BASE / "runtime"
AGENT_WORKSPACE = BASE / "agent_workspace"
MASTER = BASE / "master_tables"
OUTPUT.mkdir(parents=True, exist_ok=True)
RUNTIME.mkdir(parents=True, exist_ok=True)
AGENT_WORKSPACE.mkdir(parents=True, exist_ok=True)

# ── Skill: Round Normalization ──
ROUND_NORM = {
    "初筛": "简历初筛", "简历筛选": "简历初筛", "简历评估": "简历初筛", "简历通过": "简历初筛",
    "笔试题": "笔试", "在线测评": "笔试", "coding test": "笔试", "测评": "笔试",
    "一面": "一面", "面试1": "一面", "第一轮面试": "一面",
    "技术面": "技术一面", "技术初面": "技术一面",
    "技术二面": "技术二面", "架构面": "技术二面", "复面": "技术二面",
    "作品集": "作品集评估", "案例评估": "作品集评估",
    "业务面": "业务一面", "主管面": "业务一面",
    "终面": "终面", "负责人面": "终面", "总监面": "终面",
    "HR": "HR面", "HR沟通": "HR面",
    "Offer": "Offer沟通", "offer": "Offer沟通", "薪资沟通": "Offer沟通",
}

def norm_round(r):
    if not r: return ""
    r = r.strip()
    return ROUND_NORM.get(r, r)

# ── Skill: Result Normalization ──
RESULT_NORM = {
    "pass": "通过", "PASS": "通过", "ok": "通过", "OK": "通过",
    "建议推进": "通过", "进入下一轮": "通过", "合格": "通过",
    "未通过": "淘汰", "不通过": "淘汰", "fail": "淘汰", "FAIL": "淘汰",
    "拒绝": "淘汰", "不匹配": "淘汰",
    "hold": "待定", "pending": "待定", "待复核": "待定", "待确认": "待定",
    "Offer": "已Offer", "录用": "已Offer", "接受Offer": "已Offer",
    "发放Offer": "已Offer", "offer accepted": "已Offer",
}

def norm_result(r):
    if not r: return ""
    r = r.strip()
    return RESULT_NORM.get(r, r)

# ── Skill: Job Process Rules ──
JOB_RULES = {
    "招聘运营专员": {
        "department": "人力资源部",
        "rounds": [
            ("候选人录入", None, "简历初筛"),
            ("简历初筛", 60, "一面"),
            ("一面", 70, "HR面"),
            ("HR面", 75, "Offer沟通"),
            ("Offer沟通", None, "月末结论"),
        ]
    },
    "Python后端工程师": {
        "department": "技术研发部",
        "rounds": [
            ("候选人录入", None, "简历初筛"),
            ("简历初筛", 65, "笔试"),
            ("笔试", 70, "技术一面"),
            ("技术一面", 75, "技术二面"),
            ("技术二面", 75, "HR面"),
            ("HR面", 75, "Offer沟通"),
            ("Offer沟通", None, "月末结论"),
        ]
    },
    "产品经理": {
        "department": "产品与增长部",
        "rounds": [
            ("候选人录入", None, "简历初筛"),
            ("简历初筛", 60, "作品集评估"),
            ("作品集评估", 70, "业务一面"),
            ("业务一面", 75, "终面"),
            ("终面", 75, "Offer沟通"),
            ("Offer沟通", None, "月末结论"),
        ]
    },
}

# Build round lookup: job -> { round_name: (order, min_score, pass_to) }
def build_round_lookup(job_rules):
    lookup = {}
    for job, cfg in job_rules.items():
        d = {}
        for order, (rnd, min_score, pass_to) in enumerate(cfg["rounds"]):
            d[rnd] = {"order": order, "min_score": min_score, "pass_to": pass_to}
        lookup[job] = d
    return lookup

ROUND_LOOKUP = build_round_lookup(JOB_RULES)

ALL_ROUNDS_ORDERED = [
    "候选人录入", "简历初筛", "笔试", "一面", "技术一面", "技术二面",
    "作品集评估", "业务一面", "终面", "HR面", "Offer沟通", "月末结论"
]

# ── 1. Read source: master CSVs (Agent artifacts) ──
# Read candidate base table
candidates_raw = []
cand_path = MASTER / "候选人基础表.csv"
with cand_path.open("r", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    for row in reader:
        candidates_raw.append(row)

print(f"[step] Read {len(candidates_raw)} rows from 候选人基础表.csv", file=sys.stderr)

# Read timeline events table
events_raw = []
evt_path = MASTER / "流程事件表.csv"
with evt_path.open("r", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    for row in reader:
        events_raw.append(row)

print(f"[step] Read {len(events_raw)} rows from 流程事件表.csv", file=sys.stderr)

# ── 2. Skill: Dedup by phone+job_name or email+job_name ──
def dedup_candidates(rows):
    """Merge duplicate base rows, keep latest by some heuristic."""
    groups = defaultdict(list)
    for row in rows:
        phone = (row.get("手机号") or "").strip()
        email = (row.get("邮箱") or "").strip()
        job = (row.get("应聘岗位") or "").strip().replace("  ", " ")
        if phone and job:
            key = f"phone:{phone}::{job}"
        elif email and job:
            key = f"email:{email}::{job}"
        else:
            key = f"name:{row.get('姓名','').strip()}::{job}"
        groups[key].append(row)

    result = []
    for key, grp in groups.items():
        # Pick latest by 录入时间
        grp.sort(key=lambda r: r.get("录入时间", ""), reverse=True)
        merged = dict(grp[0])
        if len(grp) > 1:
            notes = [r.get("备注","") for r in grp if r.get("备注","")]
            merged["备注"] = "; ".join(filter(None, notes))
        result.append(merged)
    return result

candidates_deduped = dedup_candidates(candidates_raw)
print(f"[step] After dedup: {len(candidates_deduped)} candidates (from {len(candidates_raw)} rows)", file=sys.stderr)

# ── 3. Build candidate records ──
candidates = []
for row in candidates_deduped:
    phone = (row.get("手机号") or "").strip()
    email = (row.get("邮箱") or "").strip()
    name = (row.get("姓名") or "").strip()
    job = (row.get("应聘岗位") or "").strip().replace("  ", " ")

    if not phone and not email:
        print(f"[quarantine] No phone/email: {name} ({job})", file=sys.stderr)
        continue  # quarantine per skill rules

    cand = {
        "candidate_key": (row.get("候选人编号") or "").strip(),
        "application_key": f"{name}::{job}",
        "name": name,
        "phone": phone,
        "email": email,
        "age": int(row["年龄"]) if "年龄" in row and (row["年龄"] or "").strip().isdigit() else 28,
        "education": (row.get("学历") or row.get("最高学历") or "本科").strip(),
        "school": (row.get("学校") or row.get("毕业院校") or row.get("院校") or "").strip(),
        "job_name": job,
        "role_title": job,
        "years": int(row["工作年限"]) if "工作年限" in row and (row["工作年限"] or "").strip().isdigit() else 5,
        "skills": [],
        "source": (row.get("来源渠道") or "").strip(),
        "source_label": (row.get("来源渠道") or "").strip(),
        "hometown": None,
        "department": JOB_RULES.get(job, {}).get("department", None),
        "created_at": (row.get("录入时间") or "").strip(),
        "notes": (row.get("备注") or "").strip(),
    }
    # If skills column exists, parse it
    if "技能" in row and (row["技能"] or "").strip():
        cand["skills"] = [s.strip() for s in row["技能"].split(";") if s.strip()]
    elif "关键技能" in row and (row["关键技能"] or "").strip():
        cand["skills"] = [s.strip() for s in row["关键技能"].split(";") if s.strip()]
    elif "skills" in row and (row["skills"] or "").strip():
        cand["skills"] = [s.strip() for s in row["skills"].split(";") if s.strip()]

    candidates.append(cand)

print(f"[step] After quarantine: {len(candidates)} active candidates", file=sys.stderr)

# ── 4. Normalize and attach events ──
def parse_score(s):
    try:
        return int(float(s.strip().rstrip("分").strip())) if s and s.strip() else None
    except (ValueError, TypeError):
        return None

events = []
quarantined_events = 0
for row in events_raw:
    name = (row.get("姓名") or "").strip()
    phone = (row.get("手机号") or "").strip()
    email = (row.get("邮箱") or "").strip()
    job = (row.get("应聘岗位") or "").strip().replace("  ", " ")
    event_time = (row.get("事件时间") or "").strip()

    raw_round = (row.get("轮次名称") or "").strip()
    raw_result = (row.get("处理结果") or "").strip()

    nround = norm_round(raw_round)
    nresult = norm_result(raw_result)

    # If result is numeric, apply min_score rule
    score = parse_score(row.get("评分"))
    if not nresult and score is not None:
        job_lookup = ROUND_LOOKUP.get(job, {})
        rnd_info = job_lookup.get(nround, {})
        min_sc = rnd_info.get("min_score")
        if min_sc is not None and score < min_sc:
            nresult = "淘汰"
        elif min_sc is not None:
            nresult = "通过"
        else:
            nresult = "通过"

    evt = {
        "event_key": (row.get("事件编号") or "").strip(),
        "candidate_key": (row.get("候选人编号") or "").strip(),
        "name": name,
        "phone": phone,
        "email": email,
        "job_name": job,
        "mock_created_at": event_time,
        "event_time": event_time,
        "raw_round": raw_round,
        "round_name": nround,
        "raw_result": raw_result,
        "result": nresult,
        "score": score,
        "operator": (row.get("处理人") or "").strip(),
        "handler": (row.get("处理人") or "").strip(),
        "comment": (row.get("备注") or "").strip(),
        "source": "tencent_doc_master_csv",
    }

    # Try to attach to a candidate
    matched = False
    for c in candidates:
        if phone and c["phone"] == phone and c["job_name"] == job:
            evt["application_key"] = c["application_key"]
            evt["candidate_key"] = c["candidate_key"]
            matched = True
            break
        elif not phone and email and c["email"] == email and c["job_name"] == job:
            evt["application_key"] = c["application_key"]
            evt["candidate_key"] = c["candidate_key"]
            matched = True
            break
    if not matched:
        # Try name + job
        for c in candidates:
            if c["name"] == name and c["job_name"] == job:
                evt["application_key"] = c["application_key"]
                evt["candidate_key"] = c["candidate_key"]
                matched = True
                break

    if not matched:
        quarantined_events += 1
        print(f"[quarantine] Event {evt['event_key']} ({name}/{job}) no matching candidate", file=sys.stderr)
        continue

    events.append(evt)

print(f"[step] {len(events)} events attached, {quarantined_events} quarantined", file=sys.stderr)

# ── 5. Build per-application state ──
events_by_app = defaultdict(list)
for e in events:
    events_by_app[e["application_key"]].append(e)

current = []
state_counts = Counter()
role_counts = Counter()
round_counts = Counter()

# Track event dedup: same candidate + round + time + result + score
dedup_seen = set()

for c in candidates:
    app_events = events_by_app.get(c["application_key"], [])
    # Sort by event_time
    app_events.sort(key=lambda x: x["event_time"] or "")
    # Dedup: ignore events with same candidate, round, time, result, score
    unique_events = []
    seen_keys = set()
    for e in app_events:
        dk = (e["candidate_key"], e["round_name"], e.get("event_time",""),
              e.get("result",""), e.get("score"))
        if dk in seen_keys:
            continue
        seen_keys.add(dk)
        unique_events.append(e)
    app_events = unique_events

    last = app_events[-1] if app_events else None

    if last:
        nresult = last["result"]
        if nresult == "淘汰":
            state = "rejected"
        elif nresult == "已Offer":
            state = "offer"
        elif nresult == "待定":
            state = "pending"
        else:
            state = "screening"
        current_round = last["round_name"]
    else:
        state = "screening"
        current_round = "候选人录入"

    state_counts[state] += 1
    role_counts[c["role_title"]] += 1
    round_counts[current_round] += 1

    # Score and recommendation
    all_scores = [e["score"] for e in app_events if e["score"] is not None]
    if state == "rejected":
        if all_scores:
            weighted = sum(score * (1 + i * 0.2) for i, score in enumerate(all_scores)) / sum(1 + i * 0.2 for i in range(len(all_scores)))
            weighted = int(weighted)
        else:
            weighted = 40
        rec = "no_hire"
    elif state == "offer":
        if all_scores:
            weighted = sum(score * (1 + i * 0.2) for i, score in enumerate(all_scores)) / sum(1 + i * 0.2 for i in range(len(all_scores)))
            weighted = int(weighted)
        else:
            weighted = 88
        rec = "strong_hire"
    elif state == "pending":
        weighted = 65
        rec = "hold"
    else:
        # screening
        if all_scores:
            weighted = sum(score * (1 + i * 0.2) for i, score in enumerate(all_scores)) / sum(1 + i * 0.2 for i in range(len(all_scores)))
            weighted = int(weighted)
        else:
            weighted = 70
        rec = "hire" if weighted >= 66 else "strong_hire" if weighted >= 78 else ("hire" if weighted >= 66 else "no_hire")

    entry = OrderedDict([
        ("candidate_key", c["candidate_key"]),
        ("application_key", c["application_key"]),
        ("name", c["name"]),
        ("phone", c["phone"]),
        ("email", c["email"] or None),
        ("age", c["age"]),
        ("education", c["education"]),
        ("school", c["school"] or None),
        ("job_name", c["job_name"]),
        ("role_title", c["role_title"]),
        ("years", c["years"]),
        ("skills", c["skills"]),
        ("source", c["source"]),
        ("source_label", c["source_label"]),
        ("hometown", c["hometown"]),
        ("department", c["department"]),
        ("state", state),
        ("current_round", current_round),
        ("rejection_reason", last.get("comment") if state == "rejected" else None),
        ("scorecard", {"weighted_total": min(100, weighted), "recommendation": rec}),
        ("history", [
            OrderedDict([
                ("to", e["round_name"]),
                ("reason", e["result"]),
                ("ts", e["event_time"]),
            ]) for e in app_events
        ]),
    ])
    current.append(entry)

# ── 6. Build summary ──
education_counts = Counter()
age_bands = Counter()
hometown_counts = Counter()
dept_counts = Counter()
source_counts = Counter()

for c in current:
    if c["education"]: education_counts[c["education"]] += 1
    if c["age"]:
        band = f"{c['age']//10*10}-{c['age']//10*10+9}"
        age_bands[band] += 1
    if c["hometown"]: hometown_counts[c["hometown"]] += 1
    if c["department"]: dept_counts[c["department"]] += 1
    if c["source"]: source_counts[c["source"]] += 1

state = OrderedDict([
    ("generated_at", datetime.now().isoformat(timespec="seconds")),
    ("source", "openclaw_agent_tencent_docs"),
    ("summary", OrderedDict([
        ("total_candidates", len(current)),
        ("states", OrderedDict([
            ("screening", state_counts.get("screening", 0)),
            ("offer", state_counts.get("offer", 0)),
            ("pending", state_counts.get("pending", 0)),
            ("rejected", state_counts.get("rejected", 0)),
        ])),
        ("roles", OrderedDict(sorted(role_counts.items(), key=lambda x: -x[1]))),
        ("rounds", OrderedDict((r, round_counts.get(r, 0)) for r in ALL_ROUNDS_ORDERED)),
        ("sources", OrderedDict(sorted(source_counts.items(), key=lambda x: -x[1]))),
        ("education", OrderedDict(sorted(education_counts.items(), key=lambda x: -x[1]))),
        ("age_bands", OrderedDict(sorted(age_bands.items(), key=lambda x: int(x[0].split("-")[0])))),
        ("hometowns", OrderedDict(sorted(hometown_counts.items(), key=lambda x: -x[1]))),
        ("departments", OrderedDict(sorted(dept_counts.items(), key=lambda x: -x[1]))),
    ])),
    ("candidates", current),
    ("events", events),
    ("sync_log", [
        {"action": "step", "quarantined_candidates": len(candidates_raw) - len(candidates),
         "quarantined_events": quarantined_events, "source": "master_csv_agent_artifact"}])
])

# ── 7. Write outputs ──
def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    print(f"[step] Wrote {path}", file=sys.stderr)

write_json(OUTPUT / "state.json", state)

# Agent cursor
cursor = {
    "mode": "agent_event_stream",
    "mock_now": "2026-06-30 17:00",
    "processed_event_keys": [e["event_key"] for e in events if e.get("event_key")],
    "last_action": "step",
}
write_json(RUNTIME / "agent_cursor.json", cursor)

# Write sync log
write_json(AGENT_WORKSPACE / "sync_log.json", state["sync_log"])

# Write latest payload (agent artifact)
payload = {"state": state, "cursor": cursor}
write_json(AGENT_WORKSPACE / "latest_payload.json", payload)

# ── 8. Print summary ──
print(f"\n{'='*60}", file=sys.stderr)
print(f"PIPELINE STEP COMPLETE", file=sys.stderr)
print(f"  Candidates: {len(current)}", file=sys.stderr)
print(f"  Events total: {len(events)}", file=sys.stderr)
print(f"  States: {dict(state_counts)}", file=sys.stderr)
print(f"  Roles: {dict(role_counts)}", file=sys.stderr)
print(f"  Quarantined: {len(candidates_raw)-len(candidates)} candidates, {quarantined_events} events", file=sys.stderr)
print(f"{'='*60}", file=sys.stderr)

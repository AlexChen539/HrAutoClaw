---
name: "recruitment-pipeline-def"
description: "Recruitment pipeline skill: interpret general Tencent Docs/Excel HR facts into a fixed dashboard state using job-specific process rules."
---

# Recruitment Pipeline Definition

This skill is the core of the HR recruitment automation demo.

The source document should stay general. It records facts. This skill owns the process semantics.

```text
Source docs record what happened.
This skill defines what it means.
Agent applies the skill and writes the fixed dashboard contract.
```

## Core Principle

Do not make Tencent Docs or Excel encode every job-specific process in separate sheets.

The correct design is:

- Source docs are flexible and general.
- Events are time-stamped facts.
- Job process rules live in this skill.
- Agent reads source docs, applies this skill, and outputs a stable dashboard state.
- Backend may read Agent-produced files, but backend must not use old local mock input JSON as the source of truth.

## Source Scope

## Local JSON Substitute Source

Because the Tencent Docs API is currently unstable, the Agent may use this local JSON as the source of truth for demo runs:

`/Users/alex/.codex/marivis-web-demo/data/openclaw/local_source/recruitment_event_stream.json`

This file simulates Tencent Docs. It contains general candidate facts and a time-stamped recruitment event stream. The backend must not read it directly as pipeline source; only the Agent reads it, applies this skill, and writes `output/state.json`.


Primary source:

- Tencent Docs master file: `DZFFXVmdTZ0JmQ2di`
- If available, discover HR source docs from the `HR源表映射` sheet.
- If source mapping is absent, read the current master workbook/sheet set directly.
- The source can also be an uploaded Excel/TXT document with the same general columns. For the current demo, use local JSON source `data/openclaw/local_source/recruitment_event_stream.json` as a Tencent Docs API substitute.

Important:

- Do not depend on fixed column order.
- Do not require separate sheets per job or per round.
- Do not treat old `data/openclaw/input/*.json` as source data. The approved local substitute source is `data/openclaw/local_source/recruitment_event_stream.json`.
- Local files are allowed only as Agent artifacts, not as backend-owned mock input.

## Required Source Tables

The source should contain two general logical tables. Sheet names may vary.

### 1. Candidate Base Table

Purpose: who the candidate is and what they applied for.

Possible sheet names:

- `候选人基础表`
- `候选人登记`
- `候选人信息`
- `报名表`
- `HR候选人源表`

Recommended source columns:

| Logical field | Possible headers |
|---|---|
| created_at | 提交时间、录入时间、创建时间、报名时间、created_at |
| owner | HR姓名、负责人、录入人、跟进人、owner |
| name | 候选人姓名、姓名、应聘人、候选人、candidate_name、name |
| phone | 手机号、手机、电话、联系方式、mobile、phone |
| email | 邮箱、邮件、email |
| age | 年龄、age |
| education | 学历、最高学历、education |
| school | 毕业院校、学校、院校、school |
| job_name | 应聘岗位、岗位、投递岗位、职位、job、position |
| years | 工作年限、年限、经验、工作经验、years |
| skills | 关键技能、技能、标签、能力、skills |
| source_label | 候选人来源、来源、渠道、source |
| hometown | 籍贯、户籍、原籍、所在地、城市、hometown |
| department | 用工部门、部门、业务部门、department |
| notes | 备注、评价、说明、comment、notes |

### 2. Timeline Event Table

Purpose: every time-stamped recruitment fact.

Possible sheet names:

- `流程事件表`
- `招聘事件流`
- `跟进记录`
- `面试反馈`
- `候选人进展`

Recommended source columns:

| Logical field | Possible headers |
|---|---|
| event_time | 事件时间、发生时间、更新时间、面试时间、提交时间、event_time |
| name | 候选人姓名、姓名、候选人、name |
| phone | 手机号、手机、电话、联系方式、phone |
| email | 邮箱、email |
| job_name | 应聘岗位、岗位、职位、job |
| event_type | 事件类型、动作类型、记录类型、type |
| event_text | 事件描述、动作描述、跟进内容、description |
| raw_round | 原始轮次、当前轮次、面试轮次、阶段、round |
| raw_result | 原始结果、处理结果、结论、结果、result |
| score | 评分、分数、score |
| operator | 处理人、面试官、负责人、HR、operator |
| comment | 备注、评价、反馈、面试反馈、comment |
| source_sheet | 来源文档、来源表、source_sheet |

## Source Facts vs Derived Meaning

Source docs may contain loose values such as:

- `技术面`, `一面`, `面试1`, `业务评估`
- `pass`, `通过`, `建议推进`, `OK`
- `fail`, `未通过`, `不匹配`, `拒绝`
- numeric scores such as `82` without a result word

The Agent must normalize them using this skill.

## Fixed Dashboard State Contract

After each action (`reset`, `step`, `goto`, `fast-forward`), the Agent must write:

`/Users/alex/.codex/marivis-web-demo/data/openclaw/output/state.json`

The JSON must use this top-level shape:

```json
{
  "generated_at": "YYYY-MM-DDTHH:mm:ss",
  "source": "openclaw_agent_tencent_docs",
  "summary": {
    "total_candidates": 0,
    "states": {"screening": 0, "offer": 0, "pending": 0, "rejected": 0},
    "roles": {},
    "rounds": {},
    "sources": {},
    "education": {},
    "age_bands": {},
    "hometowns": {},
    "departments": {}
  },
  "candidates": [],
  "events": [],
  "sync_log": []
}
```

### Candidate State Item

Every item in `candidates` must contain these stable frontend fields:

```json
{
  "candidate_key": "string",
  "application_key": "string",
  "name": "string",
  "phone": "string",
  "email": "string|null",
  "age": 28,
  "education": "本科",
  "school": "string|null",
  "job_name": "string",
  "role_title": "string",
  "years": 5,
  "skills": ["string"],
  "source": "string",
  "source_label": "string",
  "hometown": "string|null",
  "department": "string|null",
  "state": "screening|pending|rejected|offer",
  "current_round": "string",
  "rejection_reason": "string|null",
  "scorecard": {"weighted_total": 0, "recommendation": "string"},
  "history": [{"to": "string", "reason": "string", "ts": "YYYY-MM-DD HH:mm"}]
}
```

## Controlled Enums

### Dashboard State

Only these states are allowed:

- `screening` — still in process or passed a non-final round
- `pending` — latest event says pending / waiting / hold
- `rejected` — latest valid event failed or score is below the rule threshold
- `offer` — latest valid event confirms offer / accepted / hired

### Normalized Rounds

Normalize all rounds to one of:

- 候选人录入
- 简历初筛
- 笔试
- 一面
- 技术一面
- 技术二面
- 作品集评估
- 业务一面
- 终面
- HR面
- Offer沟通
- 月末结论

### Normalized Results

Normalize results to one of:

- 新增
- 通过
- 淘汰
- 待定
- 已Offer

## Round Normalization Rules

- `初筛`, `简历筛选`, `简历评估`, `简历通过` → `简历初筛`
- `笔试题`, `在线测评`, `coding test`, `测评` → `笔试`
- `一面`, `面试1`, `第一轮面试` → `一面`
- `技术面`, `技术一面`, `技术初面` → `技术一面`
- `技术二面`, `架构面`, `复面` → `技术二面`
- `作品集`, `作品集评估`, `案例评估` → `作品集评估`
- `业务面`, `业务一面`, `主管面` → `业务一面`
- `终面`, `负责人面`, `总监面` → `终面`
- `HR`, `HR面`, `HR沟通` → `HR面`
- `Offer`, `offer`, `薪资沟通`, `Offer沟通` → `Offer沟通`

## Result Normalization Rules

- `通过`, `pass`, `PASS`, `ok`, `OK`, `建议推进`, `进入下一轮`, `合格` → `通过`
- `淘汰`, `未通过`, `不通过`, `fail`, `FAIL`, `拒绝`, `不匹配` → `淘汰`
- `待定`, `hold`, `pending`, `待复核`, `待确认` → `待定`
- `已Offer`, `Offer`, `录用`, `接受Offer`, `发放Offer`, `offer accepted` → `已Offer`
- Numeric score without explicit result:
  - compare with the current job-round `min_score`
  - score below threshold → `淘汰`
  - score meets threshold → `通过`

## Job Process Rules

These rules are authoritative. Do not require the source docs to repeat them.

### 招聘运营专员

Department: `人力资源部`

| order | normalized round | pass_to | fail_to | min_score | required |
|---:|---|---|---|---:|---|
| 1 | 候选人录入 | 简历初筛 | 淘汰 | null | true |
| 2 | 简历初筛 | 一面 | 淘汰 | 60 | true |
| 3 | 一面 | HR面 | 淘汰 | 70 | true |
| 4 | HR面 | Offer沟通 | 淘汰 | 75 | true |
| 5 | Offer沟通 | 月末结论 | 淘汰 | null | true |

说明：招聘运营专员为 2 次面试：一面、HR面。

### Python后端工程师

Department: `技术研发部`

| order | normalized round | pass_to | fail_to | min_score | required |
|---:|---|---|---|---:|---|
| 1 | 候选人录入 | 简历初筛 | 淘汰 | null | true |
| 2 | 简历初筛 | 笔试 | 淘汰 | 65 | true |
| 3 | 笔试 | 技术一面 | 淘汰 | 70 | true |
| 4 | 技术一面 | 技术二面 | 淘汰 | 75 | true |
| 5 | 技术二面 | HR面 | 淘汰 | 75 | true |
| 6 | HR面 | Offer沟通 | 淘汰 | 75 | true |
| 7 | Offer沟通 | 月末结论 | 淘汰 | null | true |

说明：Python后端工程师为 1 次笔试 + 3 次面试：笔试、技术一面、技术二面、HR面。

### 产品经理

Department: `产品与增长部`

| order | normalized round | pass_to | fail_to | min_score | required |
|---:|---|---|---|---:|---|
| 1 | 候选人录入 | 简历初筛 | 淘汰 | null | true |
| 2 | 简历初筛 | 作品集评估 | 淘汰 | 60 | true |
| 3 | 作品集评估 | 业务一面 | 淘汰 | 70 | true |
| 4 | 业务一面 | 终面 | 淘汰 | 75 | true |
| 5 | 终面 | HR面 | 淘汰 | 75 | true |
| 6 | HR面 | Offer沟通 | 淘汰 | 75 | true |
| 7 | Offer沟通 | 月末结论 | 淘汰 | null | true |

说明：产品经理为作品集评估 + 3 次面试：业务一面、终面、HR面。

## State Calculation

For every candidate application:

1. Build a dedupe key:
   - primary: `phone + job_name`
   - fallback: `email + job_name`
2. Merge duplicate base rows:
   - keep latest base fields by updated/created time
   - merge skills and notes
   - preserve source HR list
3. Attach all event rows by:
   - `phone + job_name` first
   - then `email + job_name`
   - then `name + job_name` only if unique
4. Sort events by `event_time`.
5. Ignore invalid duplicate events with same candidate, round, time, result and score.
6. For the current action:
   - `reset`: only include initial candidate rows and events at or before the demo start time
   - `step`: consume the next chronological event slice after the previous cursor
   - `goto`: include events at or before target time
   - `fast-forward`: include all events
7. Latest valid event decides current state:
   - result `淘汰` → `rejected`
   - result `待定` → `pending`
   - result `已Offer` → `offer`
   - result `通过` / `新增` → `screening`
8. Current round is the latest normalized round.
9. Weighted score:
   - average of valid numeric scores, weighted toward later events
   - if no score, infer conservative score from state: screening 70, pending 65, rejected 40, offer 88

## Demo Time Cursor

The Agent owns the demo cursor. Store it in:

`/Users/alex/.codex/marivis-web-demo/data/openclaw/runtime/agent_cursor.json`

Recommended shape:

```json
{
  "mode": "agent_event_stream",
  "mock_now": "2026-06-01 09:00",
  "processed_event_keys": [],
  "last_action": "step"
}
```

Do not use `data/openclaw/runtime/tencent_doc_cursor.json` as authoritative if it was created by the old backend mock pipeline.

## Agent Artifact Files

Agent may write local artifacts here:

- `/Users/alex/.codex/marivis-web-demo/data/openclaw/agent_workspace/latest_payload.json`
- `/Users/alex/.codex/marivis-web-demo/data/openclaw/agent_workspace/sync_log.json`
- `/Users/alex/.codex/marivis-web-demo/data/openclaw/runtime/agent_cursor.json`
- `/Users/alex/.codex/marivis-web-demo/data/openclaw/output/state.json`

Do not write or rely on these old backend mock inputs:

- `/Users/alex/.codex/marivis-web-demo/data/openclaw/input/candidates.json`
- `/Users/alex/.codex/marivis-web-demo/data/openclaw/input/timeline_events.json`
- `/Users/alex/.codex/marivis-web-demo/data/openclaw/input/job_rules.json`

## Quality Rules

- If a candidate has no phone and no email, quarantine it in `sync_log`; do not show it on the dashboard.
- If an event cannot be attached to a unique candidate, quarantine it in `sync_log`.
- Never invent a final offer/rejection without a source event or score/rule basis.
- Never change frontend contract fields freely.
- If hometown or department is missing, infer department from job rules but leave hometown as null.
- Keep all source rows traceable via `source_sheet` or `source_label`.

## Required Response

After finishing, return a concise JSON report:

```json
{
  "status": "ok",
  "source": {"type": "tencent_docs_or_excel", "master_file_id": "DZFFXVmdTZ0JmQ2di"},
  "action": "step|reset|goto|fast-forward",
  "summary": {"candidates": 0, "events_total": 0, "events_in_state": 0, "quarantined": 0},
  "files_written": [],
  "warnings": [],
  "errors": []
}
```

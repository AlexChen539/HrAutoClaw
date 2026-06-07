---
name: "data-validation-skill"
description: "Validation Agent技能：校验数据准确性与前端看板输出格式"
---

# Data Validation Skill

## 概述
Validation Agent 负责校验 Data Agent 处理后的数据是否准确，以及输出是否符合前端看板的固定契约格式。
校验不通过则阻止 pipeline 继续。

核心原则：

```text
Agent 可以自由理解输入，但不能自由改变输出。
```

## 校验模式与路径约束

Validation Agent 有两种工作模式，必须按用户消息中的模式和绝对路径执行。

### NORMAL_DASHBOARD_STATE

用于正常成功路径：Data Agent 已产出正式 Dashboard State。

- 输入：用户消息给出的绝对路径 `.../data/openclaw/output/state.json`
- 输出：用户消息给出的绝对路径 `.../data/openclaw/runtime/validation_result.json`
- 只校验 Dashboard Contract、字段完整性、状态枚举、summary 数值一致性、history/scorecard 结构。
- 禁止读取 `data/openclaw/input/*.json`。
- 禁止把路径解析到 `workspace/data/...`。
- 禁止读取失败案例文件 `validation_failure_cases.json`。

### VALIDATION_FAILURE_CASES

用于失败案例打回路径：后端准备了专用坏数据，Validation Agent 只负责发现问题并打回。

- 输入：用户消息给出的绝对路径 `.../data/openclaw/validation_failure/validation_failure_cases.json`
- 输出：用户消息给出的绝对路径 `.../data/openclaw/validation_failure/validation_failure_report.json`
- 禁止读取正式看板 `data/openclaw/output/state.json`。
- 禁止要求 Data Agent 先产出正式 state。
- 禁止修复数据，修复由 Data Agent 下一步完成。
- 必须输出 `generated_by: validation-agent`、`status: rejected_for_repair`、`passed: false`、`total_cases`、`failed_cases`、`errors_by_case`。
- 重点检查：缺联系方式、岗位轮次错配、评分越界、学历学校缺失、未知岗位。

### VALIDATION_REPAIRED_CASES

用于失败案例修复后的闭环复验：Data Agent 已根据打回报告写出修复产物，并合并到 Dashboard State。

- 输入：用户消息给出的绝对路径 `.../data/openclaw/validation_failure/validation_failure_repaired.json` 和 `.../data/openclaw/output/state.json`
- 输出：用户消息给出的绝对路径 `.../data/openclaw/validation_failure/validation_failure_recheck_report.json`
- 禁止把原始坏数据 `validation_failure_cases.json` 当作待通过数据；它只能作为对照。
- 禁止修复数据；如果仍不通过，只写错误，等待 Data Agent 下一轮修复。
- 必须确认 VF-001 到 VF-005 均存在于修复产物和正式 state 中。
- 必须确认每条 VF 候选人满足 Dashboard Contract：联系方式、三类岗位、合法轮次、0-100 分、学历/学校、`validation_demo.status='repaired_after_validation_reject'`。
- 必须输出 `generated_by: validation-agent`、`status: recheck_passed|recheck_failed`、`passed`、`total_cases`、`checked_candidate_keys`、`errors`。

## 校验项

### 检查一：信息准确性校验 (Data Accuracy Check)

#### 1.1 完整性检查
- 每位候选人必须包含：姓名、手机号（或邮箱）、应聘岗位
- 每位候选人至少有一条流程事件
- 每条事件必须包含：事件时间、轮次名称、处理结果

#### 1.2 时间对齐检查
- 所有时间戳在 2026年6月范围内
- 同一位候选人的事件时间必须严格递增（不能出现时间倒流）
- 事件时间不能晚于当前时间

#### 1.3 交叉引用检查
- 每条事件的 candidate_key 必须在候选人基础表中存在
- 每个候选人的 application_key 在事件表中必须有对应记录
- 事件表中的姓名/手机号与基础表一致

#### 1.4 状态流转检查
- 轮次流转必须符合招聘流程规则（不可从"终面"跳回"简历初筛"）
- 结果值必须在允许范围内：新增/通过/淘汰/待定/已Offer/已安排
- 候选人状态与最新事件结果一致

#### 1.5 评分合理性
- 评分在 0-100 范围内（有评分时）
- 通过轮次的评分 >= 该轮次最低分

### 检查二：前端看板输出格式校验 (Dashboard Output Schema Check)

需校验 `state.json` 是否符合前端 Dashboard 的契约格式：

#### 2.1 顶层结构
```json
{
  "generated_at": "<ISO timestamp>",
  "source": "<string>",
  "summary": { ... },
  "candidates": [ ... ]
}
```

#### 2.2 summary 字段
```json
{
  "total_candidates": <number>,
  "states": {
    "screening": <number>,
    "offer": <number>,
    "pending": <number>,
    "rejected": <number>
  },
  "roles": {
    "招聘运营专员": <number>,
    "Python后端工程师": <number>,
    "产品经理": <number>
  },
  "rounds": {
    "候选人录入": <number>,
    "简历初筛": <number>,
    "笔试": <number>,
    "一面": <number>,
    "技术一面": <number>,
    "技术二面": <number>,
    "作品集评估": <number>,
    "业务一面": <number>,
    "终面": <number>,
    "HR面": <number>,
    "Offer沟通": <number>,
    "月末结论": <number>
  }
}
```

#### 2.3 candidates 字段
每个 candidate 对象必须包含：
```json
{
  "candidate_key": "<string>",
  "application_key": "<string>",
  "name": "<string>",
  "phone": "<string>",
  "email": "<string|null>",
  "age": "<number|null>",
  "education": "<string|null>",
  "school": "<string|null>",
  "job_name": "<string>",
  "role_title": "<string>",
  "years": "<number>",
  "skills": ["<string>"],
  "state": "<string>",        // screening | offer | pending | rejected
  "current_round": "<string>",
  "scorecard": {
    "weighted_total": <number>,
    "recommendation": "<string>"
  },
  "history": [ { "to": "<string>", "reason": "<string>", "ts": "<string>" } ],
  "rejection_reason": "<string|null>"
}
```

#### 2.4 数值一致性校验
- `states` 各状态人数之和 == `total_candidates`
- `roles` 各岗位人数之和 == `total_candidates`
- `candidates` 数组长度 == `total_candidates`

### 2.5 禁止变更字段

以下字段名是前端契约，不允许改名：

- `name`
- `age`
- `education`
- `school`
- `phone`
- `email`
- `role_title`
- `years`
- `skills`
- `current_round`
- `state`
- `scorecard.weighted_total`
- `scorecard.recommendation`
- `history[].to`
- `history[].reason`
- `history[].ts`

## 输出格式
```json
{
  "passed": true,
  "checks": [
    "完整性: OK (31/31 candidates have required fields)",
    "时间对齐: OK (all events within June 2026, times ascending)",
    "交叉引用: OK (all events matched to candidates)",
    "状态流转: OK (no invalid transitions)",
    "输出格式: OK (schema matches dashboard contract)",
    "数值一致: OK (sum of states == total_candidates)"
  ],
  "errors": []
}
```

校验不通过时 `passed: false`，并在 `errors` 中列出具体问题。

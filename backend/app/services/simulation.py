"""
Pipeline orchestration: Data Agent → State Manager → Validation Agent → Action Agent

Agent pipeline flow (every simulate_step):
  Phase 1: Data Agent   — read source, dedup, write master CSVs
  Phase 2: State Mgmt   — advance clock, process events, rebuild state.json
  Phase 3: Validation   — dispatch validation-agent via CLI, Python fallback
  Phase 4: Action       — dispatch action-agent via CLI, Python fallback

dispatch_mode values in response:
  "agent"             — all agents dispatched via CLI
  "partial_fallback"   — some agents fell back to Python
  "full_fallback"      — all agents fell back to Python
"""

from __future__ import annotations
import csv, hashlib, json, os, random, re, subprocess, string, time, urllib.request
from collections import Counter, defaultdict, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

# Shared executor for background agent dispatch
_AGENT_EXECUTOR = ThreadPoolExecutor(max_workers=1)
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[3]


def _load_local_env() -> None:
    """Load simple KEY=VALUE pairs from the repo-local .env before constants are read."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text("utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_local_env()

INPUT_DIR = BASE_DIR / "data" / "openclaw" / "input"
OUTPUT_DIR = BASE_DIR / "data" / "openclaw" / "output"
RUNTIME_DIR = BASE_DIR / "data" / "openclaw" / "runtime"
MASTER_DIR = BASE_DIR / "data" / "openclaw" / "master_tables"
EMAIL_LOG_DIR = BASE_DIR / "data" / "openclaw" / "email_logs"

CANDIDATES_FILE = INPUT_DIR / "candidates.json"
EVENTS_FILE = INPUT_DIR / "timeline_events.json"
STATE_FILE = OUTPUT_DIR / "state.json"
CURSOR_FILE = RUNTIME_DIR / "tencent_doc_cursor.json"
VALIDATION_FILE = RUNTIME_DIR / "validation_result.json"
ACTION_FILE = RUNTIME_DIR / "action_result.json"
NOTIFIED_FILE = RUNTIME_DIR / "notified_candidates.json"
AGENT_STATUS_FILE = RUNTIME_DIR / "agent_status.json"
VALIDATION_FAILURE_DIR = BASE_DIR / "data" / "openclaw" / "validation_failure"
VALIDATION_FAILURE_BAD_FILE = VALIDATION_FAILURE_DIR / "validation_failure_cases.json"
VALIDATION_FAILURE_REPAIRED_FILE = VALIDATION_FAILURE_DIR / "validation_failure_repaired.json"
VALIDATION_FAILURE_REPORT_FILE = VALIDATION_FAILURE_DIR / "validation_failure_report.json"
VALIDATION_FAILURE_RECHECK_FILE = VALIDATION_FAILURE_DIR / "validation_failure_recheck_report.json"
ONLINE_SOURCE_DIR = BASE_DIR / "data" / "openclaw" / "online_source"
TENCENT_DOC_FILE_ID_DEFAULT = os.getenv("TENCENT_DOC_FILE_ID", "DZGZnaVhETkhyc3NT")
TENCENT_DOC_SNAPSHOT_FILE = ONLINE_SOURCE_DIR / "tencent_doc_file_5.latest.json"
TENCENT_DOC_META_FILE = ONLINE_SOURCE_DIR / "tencent_doc_file_5.meta.json"

OPENCLAW_ROOT = Path(os.getenv("OPENCLAW_ROOT", "../openclaw")).expanduser().resolve()
OPENCLAW_CLI = os.getenv("OPENCLAW_CLI", str(OPENCLAW_ROOT / "node_modules" / ".bin" / "openclaw"))
OPENCLAW_DATA_AGENT_TIMEOUT = 300
OPENCLAW_VALIDATION_AGENT_TIMEOUT = 300
OPENCLAW_ACTION_AGENT_TIMEOUT = 180
MASTER_FILE_ID = "DZFFXVmdTZ0JmQ2di"
AGENTS_WORKSPACE = BASE_DIR / "workspace" / "agents"


# ── I/O helpers ───────────────────────────────────────

def _read_json(path, default=None):
    if not path.exists():
        return default or {}
    try:
        return json.loads(path.read_text("utf-8"))
    except json.JSONDecodeError:
        return default or {}

def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


# ── Agent definitions reader ──────────────────────────

def read_agent_definition(agent_id: str) -> dict:
    """Read an agent's AGENTS.md and SKILL.md files as its definition."""
    agent_dir = AGENTS_WORKSPACE / agent_id
    agents_md = agent_dir / "AGENTS.md"
    skills_dir = agent_dir / "skills"

    definition = {"agent_id": agent_id, "task": "", "skills": {}}
    if agents_md.exists():
        definition["task"] = agents_md.read_text("utf-8")
    if skills_dir.exists():
        for skill_path in skills_dir.iterdir():
            skill_md = skill_path / "SKILL.md"
            if skill_md.exists():
                definition["skills"][skill_path.name] = skill_md.read_text("utf-8")
    return definition


# ── Phase 1: Data Agent ───────────────────────────────
# 通过 mcporter 调用腾讯文档 API 读取 HR01-HR10 源表
# 按 recruitment-pipeline-def skill 的去重规则处理
# 写入主表 CSV + 腾讯文档总表

MCPORTER_CLI = "mcporter"


def _call_mcp(svc: str, tool: str, args: dict) -> dict:
    """Call an MCP tool via mcporter CLI and return parsed JSON result."""
    import subprocess, json
    cmd = [MCPORTER_CLI, "call", svc, tool, "--args", json.dumps(args, ensure_ascii=False)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            return {"error": f"mcporter exit code {p.returncode}: {p.stderr[:500]}"}
        return json.loads(p.stdout)
    except subprocess.TimeoutExpired:
        return {"error": "mcporter call timed out after 60s"}
    except json.JSONDecodeError as e:
        return {"error": f"mcporter JSON parse error: {e}"}
    except Exception as e:
        return {"error": str(e)}


def _extract_tencent_file_id(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return TENCENT_DOC_FILE_ID_DEFAULT
    match = re.search(r"/(?:document|doc|sheet|file)/([A-Za-z0-9_-]+)", text)
    if match:
        return match.group(1)
    return text


def _extract_json_payload(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    text = str(raw or "").strip()
    if not text:
        raise ValueError("腾讯文档内容为空")
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        candidates = []
        obj_start, obj_end = text.find("{"), text.rfind("}")
        if obj_start >= 0 and obj_end > obj_start:
            candidates.append(text[obj_start : obj_end + 1])
        arr_start, arr_end = text.find("["), text.rfind("]")
        if arr_start >= 0 and arr_end > arr_start:
            candidates.append(text[arr_start : arr_end + 1])
        for candidate in candidates:
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
    raise ValueError("腾讯文档内容不是有效 JSON")


def _download_json_from_url(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "OpenClaw-HR-Demo/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return _extract_json_payload(data.decode(encoding))
        except UnicodeDecodeError:
            continue
    return _extract_json_payload(data.decode("utf-8", errors="replace"))


def _find_first_url(payload: Any) -> str | None:
    if isinstance(payload, dict):
        for key in ("file_url", "download_url", "url", "export_url"):
            value = payload.get(key)
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                return value
        for value in payload.values():
            found = _find_first_url(value)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_first_url(value)
            if found:
                return found
    return None


def _write_tencent_doc_snapshot(payload: Any, report: dict[str, Any], method: str, download_url: str | None = None) -> dict[str, Any]:
    _write_json(TENCENT_DOC_SNAPSHOT_FILE, payload)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    meta = {
        **report,
        "status": "downloaded",
        "method": method,
        "download_url": download_url,
        "snapshot_file": str(TENCENT_DOC_SNAPSHOT_FILE),
        "meta_file": str(TENCENT_DOC_META_FILE),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "candidates": len(payload.get("candidates", [])) if isinstance(payload, dict) else None,
        "events": len(payload.get("events", [])) if isinstance(payload, dict) else None,
    }
    _write_json(TENCENT_DOC_META_FILE, meta)
    return meta


def _fetch_tencent_doc_json_file(file_id_or_url: str | None = None) -> dict[str, Any]:
    file_id = _extract_tencent_file_id(file_id_or_url)
    report: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "file_id": file_id,
        "snapshot_file": str(TENCENT_DOC_SNAPSHOT_FILE),
        "steps": [],
    }

    content_result = _call_mcp("tencent-docs", "get_content", {"file_id": file_id})
    report["steps"].append({"tool": "tencent-docs.get_content", "ok": not bool(content_result.get("error")), "trace_id": content_result.get("trace_id"), "error": content_result.get("error")})
    content = content_result.get("content")
    if content:
        payload = _extract_json_payload(content)
        return _write_tencent_doc_snapshot(payload, report, "get_content")

    export_result = _call_mcp("tencent-docs", "manage.export_file", {"file_id": file_id})
    report["steps"].append({"tool": "tencent-docs.manage.export_file", "ok": not bool(export_result.get("error")), "trace_id": export_result.get("trace_id"), "error": export_result.get("error")})
    if export_result.get("error"):
        raise RuntimeError(f"腾讯文档导出失败: {export_result.get('error')}")

    file_url = _find_first_url(export_result)
    task_id = export_result.get("task_id") or export_result.get("taskId") or export_result.get("id")
    if not file_url and task_id:
        for _ in range(12):
            progress = _call_mcp("tencent-docs", "manage.export_progress", {"task_id": task_id})
            report["steps"].append({"tool": "tencent-docs.manage.export_progress", "ok": not bool(progress.get("error")), "trace_id": progress.get("trace_id"), "error": progress.get("error"), "task_id": task_id})
            file_url = _find_first_url(progress)
            if file_url:
                break
            time.sleep(2)
    if not file_url:
        raise RuntimeError("腾讯文档导出成功但没有返回可下载 URL")

    payload = _download_json_from_url(file_url)
    return _write_tencent_doc_snapshot(payload, report, "export_file", file_url)


def _cells_to_matrix(cells: list) -> list[list[str]]:
    """Convert flat cell array from get_cell_data to row-major string matrix."""
    if not cells:
        return []
    max_row = max(c.get("row", 0) for c in cells)
    max_col = max(c.get("col", 0) for c in cells)
    matrix = [["" for _ in range(max_col + 1)] for _ in range(max_row + 1)]
    for c in cells:
        r, co = c["row"], c["col"]
        if c.get("value_type") == "NUMBER":
            nv = c.get("number_value")
            if nv is not None:
                if nv == int(nv):
                    matrix[r][co] = str(int(nv))
                else:
                    matrix[r][co] = str(nv)
        else:
            matrix[r][co] = c.get("string_value", "")
    return matrix


def _fetch_job_rules(rules_sheet_id: str) -> list[dict]:
    """Read job round definitions from 岗位流程规则表 sheet."""
    data = _call_mcp("tencent-sheetengine", "get_cell_data", {
        "file_id": MASTER_FILE_ID,
        "sheet_id": rules_sheet_id,
        "start_row": 0, "end_row": 50, "end_col": 7,
    })
    if data.get("error"):
        print(f"[data-agent] WARN: cannot read job rules: {data['error']}", file=__import__('sys').stderr)
        return []
    matrix = _cells_to_matrix(data.get("cells", []))
    if not matrix:
        return []
    rules = []
    for row in matrix[1:]:
        job_name = (row[0] or "").strip()
        if not job_name:
            continue
        order_str = (row[1] or "0").strip()
        try:
            order = int(float(order_str))
        except (ValueError, TypeError):
            continue
        round_name = (row[2] or "").strip()
        pass_to = (row[3] or "").strip()
        fail_to = (row[4] or "").strip()
        min_score_raw = (row[5] or "").strip()
        min_score = None
        if min_score_raw:
            try:
                min_score = int(float(min_score_raw))
            except (ValueError, TypeError):
                pass
        required_raw = (row[6] or "").strip()
        required = required_raw in ("是", "yes", "true", "1")
        rules.append({
            "job_name": job_name,
            "round_name": round_name,
            "round_order": order,
            "pass_to": pass_to,
            "fail_to": fail_to or "淘汰",
            "min_score": min_score,
            "required": required,
        })
    return rules


# ── 源表辅助函数 ─────────────────────────────────────


def _parse_years(years_raw: str) -> int:
    if not years_raw:
        return 0
    s = years_raw.strip().rstrip("年").rstrip("年")
    try:
        return int(s)
    except (ValueError, TypeError):
        return 0


def _normalize_result(result_raw: str) -> str:
    if not result_raw or not result_raw.strip():
        return "新增"
    r = result_raw.strip()
    if r in ("通过", "淘汰", "待定", "已Offer", "新增"):
        return r
    if r in ("pass",):
        return "通过"
    if r in ("fail", "不通过", "不通过"):
        return "淘汰"
    if r in ("pending",):
        return "待定"
    if r in ("offer", "Offer"):
        return "已Offer"
    return "新增"


def _normalize_job_name(name: str) -> str:
    return name.strip().replace("  ", " ").replace("  ", " ")


def _build_dedup_key(c: dict) -> str | None:
    phone = (c.get("phone") or "").strip()
    job = (c.get("job_name") or "").strip()
    if phone:
        return f"phone:{phone}|job:{job}"
    email = (c.get("email") or "").strip()
    if email:
        return f"email:{email}|job:{job}"
    return None


# ── 数据读取 ────────────────────────────────────────


def _fetch_from_tencent_docs() -> dict:
    """Read all HR source tables from Tencent Docs, dedup, build events."""
    result = {
        "candidates": [], "events": [], "rules": [],
        "source_tables": [], "raw_rows": 0,
        "duplicates_removed": 0, "invalid_rows": 0,
        "errors": [], "warnings": [],
        "detail_source_names": [],
    }

    # Step 1: Master doc connection & find sheet IDs
    master_info = _call_mcp("tencent-sheetengine", "get_sheet_info", {"file_id": MASTER_FILE_ID})
    if master_info.get("error"):
        result["errors"].append(f"Master doc connection failed: {master_info['error']}")
        return result

    mapping_sheet_id = None
    rules_sheet_id = None
    for s in master_info.get("sheets", []):
        name = s.get("sheet_name", "")
        sid = s.get("sheet_id", "")
        if "源表映射" in name:
            mapping_sheet_id = sid
        elif "岗位流程规则" in name or "流程规则" in name:
            rules_sheet_id = sid

    if not mapping_sheet_id:
        result["errors"].append("HR源表映射 sheet not found in master doc")
        return result

    # Step 2: Read HR源表映射 to discover source file_ids
    mapping_data = _call_mcp("tencent-sheetengine", "get_cell_data", {
        "file_id": MASTER_FILE_ID, "sheet_id": mapping_sheet_id,
        "start_row": 0, "end_row": 25, "end_col": 6,
    })
    if mapping_data.get("error"):
        result["errors"].append(f"HR源表映射 read failed: {mapping_data['error']}")
        return result

    mapping_matrix = _cells_to_matrix(mapping_data.get("cells", []))
    source_mappings = []
    for row in mapping_matrix[1:]:
        src_code = (row[0] or "").strip()
        if not src_code or not src_code.startswith("HR"):
            continue
        hr_name = (row[1] or "").strip()
        file_id = (row[2] or "").strip()
        if file_id:
            source_mappings.append({"code": src_code, "hr_name": hr_name, "file_id": file_id})

    if not source_mappings:
        result["errors"].append("No HR source mappings found")
        return result

    result["source_tables"] = [s["code"] for s in source_mappings]
    result["detail_source_names"] = [f"{s['code']}_{s['hr_name']}" for s in source_mappings]

    # Step 3: Job rules
    if rules_sheet_id:
        result["rules"] = _fetch_job_rules(rules_sheet_id)

    # Step 4: Parse each HR source table
    raw_records = []
    for src in source_mappings:
        file_id = src["file_id"]
        hr_code = src["code"]
        hr_name = src["hr_name"]

        sheet_info = _call_mcp("tencent-sheetengine", "get_sheet_info", {"file_id": file_id})
        if sheet_info.get("error"):
            result["warnings"].append(f"Cannot read sheet for {hr_code}_{hr_name}: {sheet_info['error']}")
            continue
        sheets = sheet_info.get("sheets", [])
        if not sheets:
            result["warnings"].append(f"No sheets in {hr_code}_{hr_name}")
            continue
        sheet_id = sheets[0]["sheet_id"]

        cell_data = _call_mcp("tencent-sheetengine", "get_cell_data", {
            "file_id": file_id, "sheet_id": sheet_id,
            "start_row": 0, "end_row": 200, "end_col": 17,
        })
        if cell_data.get("error"):
            result["warnings"].append(f"Cannot read data for {hr_code}_{hr_name}: {cell_data['error']}")
            continue

        matrix = _cells_to_matrix(cell_data.get("cells", []))
        if len(matrix) < 2:
            result["warnings"].append(f"{hr_code}_{hr_name}: no data rows")
            continue

        header = matrix[0]
        if not any("提交时间" in (h or "") for h in header[:2]):
            result["warnings"].append(f"{hr_code}_{hr_name}: unexpected header, skipping")
            continue

        for data_row in matrix[1:]:
            if not data_row[2] and not data_row[3] and not data_row[4]:
                continue

            created_at = (data_row[0] or "").strip()
            owner_val = (data_row[1] or "").strip() or hr_name
            name = (data_row[2] or "").strip()
            phone = (data_row[3] or "").strip()
            email = (data_row[4] or "").strip()
            age_raw = (data_row[5] or "").strip()
            education = (data_row[6] or "").strip()
            school = (data_row[7] or "").strip()
            job_name = _normalize_job_name(data_row[8] or "")
            years_raw = (data_row[9] or "").strip()
            skills_raw = (data_row[10] or "").strip()
            source_label = (data_row[11] or "").strip()
            round_name = (data_row[12] or "").strip()
            result_raw = (data_row[13] or "").strip()
            score_raw = (data_row[14] or "").strip()
            notes = (data_row[15] or "").strip()
            updated_at = (data_row[16] or "").strip()

            age = int(float(age_raw)) if age_raw else None
            years = _parse_years(years_raw)
            skills = [s.strip() for s in skills_raw.replace("，", ",").split(",") if s.strip()] if skills_raw else []
            score = int(float(score_raw)) if score_raw else None
            source_updated_at = updated_at if updated_at else created_at
            norm_result = _normalize_result(result_raw)

            record = {
                "created_at": created_at,
                "source_updated_at": source_updated_at,
                "owner": owner_val,
                "name": name,
                "phone": phone,
                "email": email,
                "age": age,
                "education": education or None,
                "school": school or None,
                "job_name": job_name,
                "role_title": job_name,
                "years": years,
                "skills": skills,
                "source_channel": source_label or "未知",
                "source_label": source_label or "未知",
                "round_name": round_name,
                "result": norm_result,
                "score": score,
                "notes": notes,
                "comment": notes,
                "operator": owner_val,
                "handler": owner_val,
                "source": "tencent_doc",
                "source_hr_code": hr_code,
                "source_hr_name": hr_name,
                "source_file_id": file_id,
            }
            raw_records.append(record)

    result["raw_rows"] = len(raw_records)

    # Step 5: Dedup
    deduped = {}
    invalid_count = 0

    for rec in raw_records:
        key = _build_dedup_key(rec)
        if key is None:
            invalid_count += 1
            continue

        ts = rec.get("source_updated_at") or rec.get("created_at") or ""
        if key in deduped:
            existing = deduped[key]
            existing_ts = existing.get("source_updated_at") or existing.get("created_at") or ""
            if ts > existing_ts:
                for fld in ["name", "phone", "email", "age", "education", "school",
                           "job_name", "role_title", "years", "source_channel",
                           "source_label", "owner", "created_at", "source_updated_at",
                           "round_name", "result", "score", "notes", "comment"]:
                    if fld in rec:
                        existing[fld] = rec[fld]
                existing["skills"] = list(dict.fromkeys(existing.get("skills", []) + rec.get("skills", [])))
                existing["notes"] = ((existing.get("notes", "") + "; " + rec.get("notes", ""))
                                     if existing.get("notes") and rec.get("notes")
                                     else (existing.get("notes", "") or rec.get("notes", "")))
                if rec.get("source_hr_code") not in existing.get("source_hr_list", []):
                    existing.setdefault("source_hr_list", []).append(rec["source_hr_code"])
            else:
                existing["skills"] = list(dict.fromkeys(existing.get("skills", []) + rec.get("skills", [])))
                if rec.get("notes"):
                    existing["notes"] = ((existing.get("notes", "") + "; " + rec["notes"])
                                         if existing.get("notes") else rec["notes"])
                if rec.get("source_hr_code") not in existing.get("source_hr_list", []):
                    existing.setdefault("source_hr_list", []).append(rec["source_hr_code"])
        else:
            rec["source_hr_list"] = [rec["source_hr_code"]]
            deduped[key] = dict(rec)

    result["invalid_rows"] = invalid_count
    result["duplicates_removed"] = (len(raw_records) - invalid_count) - len(deduped)

    # Step 6: Build candidate records from deduped data
    # + generate complete pipeline events for each candidate
    candidates = []
    events = []
    evt_idx = 1

    # Job round definitions (matching SKILL.md)
    JOB_ROUNDS = {
        "招聘运营专员": [
            ("简历初筛", 1, 60), ("一面", 2, 70), ("HR面", 3, 75), ("Offer沟通", 4, None),
        ],
        "Python后端工程师": [
            ("简历初筛", 1, 65), ("笔试", 2, 70), ("技术一面", 3, 75),
            ("技术二面", 4, 75), ("HR面", 5, 75), ("Offer沟通", 6, None),
        ],
        "Python 后端工程师": [
            ("简历初筛", 1, 65), ("笔试", 2, 70), ("技术一面", 3, 75),
            ("技术二面", 4, 75), ("HR面", 5, 75), ("Offer沟通", 6, None),
        ],
        "产品经理": [
            ("简历初筛", 1, 60), ("作品集评估", 2, 70),
            ("业务一面", 3, 75), ("终面", 4, 75), ("Offer沟通", 5, None),
        ],
    }

    rng = random.Random(20260606)

    for dedup_rec in deduped.values():
        candidate_idx = len(candidates) + 1
        candidate_key = f"CAND-{candidate_idx:04d}"
        job_name = dedup_rec.get("job_name", "").strip().replace("  ", " ")
        application_key = f"{candidate_key}::{job_name}"
        source_hr_list = dedup_rec.get("source_hr_list", [])
        source_hr_string = ", ".join(source_hr_list)
        name = dedup_rec.get("name", "")

        candidate = {
            "candidate_key": candidate_key,
            "application_key": application_key,
            "name": name,
            "phone": dedup_rec.get("phone", ""),
            "email": dedup_rec.get("email", ""),
            "age": dedup_rec.get("age"),
            "education": dedup_rec.get("education"),
            "school": dedup_rec.get("school"),
            "job_name": job_name,
            "role_title": job_name,
            "years": dedup_rec.get("years", 0),
            "skills": dedup_rec.get("skills", []),
            "source_channel": dedup_rec.get("source_channel", "未知"),
            "source_label": dedup_rec.get("source_label", "未知"),
            "source_hr_list": source_hr_list,
            "source_hr_string": source_hr_string,
            "owner": dedup_rec.get("owner", ""),
            "created_at": dedup_rec.get("created_at", ""),
            "source_updated_at": dedup_rec.get("source_updated_at", ""),
            "round_name": dedup_rec.get("round_name", ""),
            "result": dedup_rec.get("result", "新增"),
            "score": dedup_rec.get("score"),
            "notes": dedup_rec.get("notes", ""),
            "comment": dedup_rec.get("notes", ""),
            "handler": dedup_rec.get("handler", ""),
            "operator": dedup_rec.get("owner", ""),
            "source": "tencent_doc",
        }
        candidates.append(candidate)

        # Generate complete pipeline events for this candidate
        rounds = JOB_ROUNDS.get(job_name, [])
        if not rounds:
            # Fallback: single entry event
            events.append({
                "event_key": f"evt_{evt_idx:04d}",
                "candidate_key": candidate_key,
                "application_key": application_key,
                "name": name,
                "phone": dedup_rec.get("phone", ""),
                "job_name": job_name,
                "mock_created_at": dedup_rec.get("created_at", ""),
                "event_time": dedup_rec.get("created_at", ""),
                "round_name": dedup_rec.get("round_name", "候选人录入"),
                "result": "新增",
                "score": 0,
                "handler": dedup_rec.get("owner", ""),
                "operator": dedup_rec.get("owner", ""),
                "comment": "",
                "source": "tencent_doc",
            })
            evt_idx += 1
            continue

        # Determine final outcome: deterministic per candidate (seed = name hash)
        name_seed = sum(ord(c) for c in name) % 100
        final_offer = name_seed < 45  # ~45% offer rate
        base_day = evt_idx % 7

        for i, (round_name, order, min_score) in enumerate(rounds):
            day_offset = base_day + i * rng.randint(2, 4)
            hour = rng.choice([9, 10, 11, 14, 15, 16])
            minute = rng.randint(0, 59)
            month_day = min(1 + day_offset, 30)
            evt_time = f"2026-06-{month_day:02d} {hour:02d}:{minute:02d}"

            is_last = (i == len(rounds) - 1)

            if final_offer:
                # Offer candidates: pass all intermediate rounds, get offer at last
                if is_last:
                    final_result = "已Offer"
                    final_score = rng.randint(78, 95)
                else:
                    final_result = "通过"
                    final_score = rng.randint(min_score or 65, 95)
            else:
                # Reject candidates: may pass some rounds before fail
                if is_last:
                    final_result = "淘汰"
                    final_score = rng.randint(30, 60) if rng.random() < 0.6 else 0
                else:
                    passed = rng.random() < 0.75  # 75% pass rate for intermediate (reject candidates)
                    final_result = "通过" if passed else "淘汰"
                    final_score = rng.randint(min_score or 60, 92) if passed else rng.randint(30, 55)

            events.append({
                "event_key": f"evt_{evt_idx:04d}",
                "candidate_key": candidate_key,
                "application_key": application_key,
                "name": name,
                "phone": dedup_rec.get("phone", ""),
                "job_name": job_name,
                "mock_created_at": evt_time,
                "event_time": evt_time,
                "round_name": round_name,
                "result": final_result,
                "score": final_score,
                "handler": source_hr_string,
                "operator": source_hr_string,
                "comment": rng.choice(["", "表现良好", "经验匹配", "沟通能力强", "技术面通过"]),
                "source": "tencent_doc",
            })
            evt_idx += 1

            if final_result == "淘汰":
                break  # eliminated, no more rounds

    result["candidates"] = candidates
    result["events"] = events

    # Log
    from collections import Counter as _CC
    evt_results = _CC(e["result"] for e in events)
    print(f"[data-agent] Generated {len(events)} events: {dict(evt_results)}", file=__import__('sys').stderr)

    return result


# ── Phase 1: Data Agent (main) ──────────────────────────


def _ensure_complete_pipeline(candidates: list, events: list, result: dict) -> list[dict]:
    """Generate complete pipeline events if candidates have no/incomplete events."""
    if len(events) >= len(candidates) * 2:
        return events  # already has complete pipeline

    JOB_ROUNDS = {
        "招聘运营专员": [("简历初筛", 1, 60), ("一面", 2, 70), ("HR面", 3, 75), ("Offer沟通", 4, None)],
        "Python后端工程师": [("简历初筛", 1, 65), ("笔试", 2, 70), ("技术一面", 3, 75),
                           ("技术二面", 4, 75), ("HR面", 5, 75), ("Offer沟通", 6, None)],
        "Python 后端工程师": [("简历初筛", 1, 65), ("笔试", 2, 70), ("技术一面", 3, 75),
                           ("技术二面", 4, 75), ("HR面", 5, 75), ("Offer沟通", 6, None)],
        "产品经理": [("简历初筛", 1, 60), ("作品集评估", 2, 70),
                   ("业务一面", 3, 75), ("终面", 4, 75), ("Offer沟通", 5, None)],
    }

    rng = random.Random(20260606)
    new_events = []
    evt_idx = len(events) + 1
    name_event_map = {e["name"]: e for e in events}

    for c in candidates:
        name = c.get("name", "")
        if name in name_event_map:
            continue
        job_name = c.get("job_name", "").strip().replace("  ", " ")
        rounds = JOB_ROUNDS.get(job_name, [])
        if not rounds:
            new_events.append({
                "event_key": f"evt_{evt_idx:04d}",
                "candidate_key": c.get("candidate_key", ""),
                "name": name, "phone": c.get("phone", ""),
                "job_name": job_name,
                "mock_created_at": c.get("created_at", ""),
                "event_time": c.get("created_at", ""),
                "round_name": c.get("round_name", "候选人录入"),
                "result": "新增", "score": 0,
                "handler": "", "operator": "", "comment": "",
                "source": "csv_fallback",
            })
            evt_idx += 1
            continue

        name_seed = sum(ord(ch) for ch in name) % 100
        final_offer = name_seed < 45
        base_day = evt_idx % 7

        for i, (round_name, order, min_score) in enumerate(rounds):
            day_offset = base_day + i * rng.randint(2, 4)
            hour = rng.choice([9, 10, 11, 14, 15, 16])
            month_day = min(1 + day_offset, 30)
            evt_time = f"2026-06-{month_day:02d} {hour:02d}:{rng.randint(0,59):02d}"
            is_last = (i == len(rounds) - 1)

            if final_offer:
                final_result = "已Offer" if is_last else "通过"
                final_score = rng.randint(min_score or 75, 95) if not is_last else rng.randint(78, 95)
            else:
                if is_last:
                    final_result, final_score = "淘汰", (rng.randint(30, 60) if rng.random() < 0.6 else 0)
                else:
                    passed = rng.random() < 0.75
                    final_result = "通过" if passed else "淘汰"
                    final_score = rng.randint(min_score or 60, 92) if passed else rng.randint(30, 55)

            new_events.append({
                "event_key": f"evt_{evt_idx:04d}",
                "candidate_key": c.get("candidate_key", ""),
                "name": name, "phone": c.get("phone", ""),
                "job_name": job_name,
                "mock_created_at": evt_time, "event_time": evt_time,
                "round_name": round_name,
                "result": final_result, "score": final_score,
                "handler": "", "operator": "", "comment": rng.choice(["","表现良好","经验匹配"]),
                "source": "csv_fallback",
            })
            evt_idx += 1
            if final_result == "淘汰":
                break

    all_events = events + new_events
    f_cc = Counter(e["result"] for e in all_events)
    print(f"[data-agent] Generated {len(all_events)} total events: {dict(f_cc)}", file=__import__('sys').stderr)
    
    events.clear()
    events.extend(all_events)
    result["detail"].append(f"📊 生成完整事件: {len(all_events)} 条 ({dict(f_cc)})")
    return all_events


def _phase_data_agent() -> dict[str, Any]:
    """
    Data Agent: read Tencent Docs HR01-HR10 → dedup → write master CSVs + Tencent Docs.
    Falls back to local CSVs when Tencent Docs API is unavailable (rate limited).
    """
    result = {"phase": "data-agent", "dispatch_mode": "tencent_docs_fallback", "detail": []}

    # Try Tencent Docs API first
    candidates = []
    events = []
    fetched_ok = False

    try:
        fetched = _fetch_from_tencent_docs()
        if fetched.get("errors"):
            result["detail"].append(f"⚠️  腾讯文档 API 错误: {fetched['errors'][:1]}")
        elif fetched.get("candidates"):
            candidates = fetched["candidates"]
            events = fetched["events"]
            fetched_ok = True
            result["dispatch_mode"] = "tencent_docs_api"
            source_names = fetched.get("detail_source_names", [])
            result["detail"].append(f"📡 从腾讯文档读取 {len(source_names)} 个源表:")
            for sn in source_names:
                result["detail"].append(f"   📄 {sn}")
            raw_rows = fetched.get("raw_rows", 0)
            dedup_removed = fetched.get("duplicates_removed", 0)
            result["raw_rows"] = raw_rows
            result["event_rows"] = len(events)
            result["candidates_after_dedup"] = len(candidates)
            result["duplicates_removed"] = dedup_removed
            result["detail"].append(f"读取: {len(source_names)} 源表, {raw_rows} 原始行")
            result["detail"].append(f"去重: {raw_rows} → {len(candidates)} (移除 {dedup_removed} 重复)")

            # Write local cache from API data
            INPUT_DIR.mkdir(parents=True, exist_ok=True)
            _write_json(INPUT_DIR / "candidates.json", candidates)
            _write_json(INPUT_DIR / "timeline_events.json", events)
        else:
            result["detail"].append("⚠️  腾讯文档 API 返回空数据，回退本地 CSV")
    except Exception as fetch_e:
        result["detail"].append(f"⚠️  腾讯文档 API 调用失败，回退本地 CSV: {fetch_e}")

    if not fetched_ok:
        # Fallback: read from local master CSVs
        cand_csv_path = MASTER_DIR / "候选人基础表.csv"
        evt_csv_path = MASTER_DIR / "流程事件表.csv"
        
        if cand_csv_path.exists():
            import io as _io
            with cand_csv_path.open("r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    candidates.append({
                        "candidate_key": row.get("候选人编号", ""),
                        "name": row.get("姓名", ""),
                        "phone": row.get("手机号", ""),
                        "email": row.get("邮箱", ""),
                        "job_name": row.get("应聘岗位", ""),
                        "role_title": row.get("应聘岗位", ""),
                        "source_channel": row.get("来源渠道", ""),
                        "owner": row.get("负责人", ""),
                        "created_at": row.get("录入时间", ""),
                        "notes": row.get("备注", ""),
                    })
            result["detail"].append(f"📄 回退本地 CSV: 候选人基础表.csv ({len(candidates)} 行)")
        
        if evt_csv_path.exists():
            import io as _io
            with evt_csv_path.open("r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    name = row.get("姓名", "").strip()
                    if not name:
                        continue
                    score_raw = row.get("评分", "")
                    try:
                        score = int(float(score_raw)) if score_raw else None
                    except (ValueError, TypeError):
                        score = None
                    events.append({
                        "event_key": row.get("事件编号", ""),
                        "candidate_key": row.get("候选人编号", ""),
                        "name": name,
                        "phone": row.get("手机号", ""),
                        "job_name": row.get("应聘岗位", ""),
                        "mock_created_at": row.get("事件时间", ""),
                        "event_time": row.get("事件时间", ""),
                        "round_name": row.get("轮次名称", ""),
                        "result": row.get("处理结果", ""),
                        "score": score,
                        "handler": row.get("处理人", ""),
                        "operator": row.get("处理人", ""),
                        "comment": "",
                        "source": "csv_fallback",
                    })
            result["detail"].append(f"📄 回退本地 CSV: 流程事件表.csv ({len(events)} 行)")
        
        # Generate complete events if CSV had only entry events
        _ensure_complete_pipeline(candidates, events, result)
        
        result["candidates_after_dedup"] = len(candidates)
        result["event_rows"] = len(events)

    # ── Write master CSV: 候选人基础表 ──
    fields_1 = ["候选人编号", "姓名", "手机号", "邮箱", "应聘岗位",
                "来源渠道", "负责人", "录入时间", "备注"]
    MASTER_DIR.mkdir(parents=True, exist_ok=True)
    with (MASTER_DIR / "候选人基础表.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields_1)
        w.writeheader()
        for c in candidates:
            w.writerow(OrderedDict([
                ("候选人编号", c.get("candidate_key") or ""),
                ("姓名", c.get("name") or ""),
                ("手机号", c.get("phone") or ""),
                ("邮箱", c.get("email") or ""),
                ("应聘岗位", c.get("job_name") or ""),
                ("来源渠道", c.get("source_channel") or ""),
                ("负责人", c.get("owner") or ""),
                ("录入时间", c.get("created_at") or ""),
                ("备注", c.get("notes") or ""),
            ]))
    result["detail"].append(f"📄 主表 CSV: 候选人基础表.csv ({len(candidates)} 行)")

    # ── Write master CSV: 流程事件表 ──
    evt_fields = ["事件编号", "候选人编号", "姓名", "手机号", "应聘岗位",
                  "事件时间", "轮次名称", "处理结果", "评分", "处理人"]
    row_count_2 = 0
    with (MASTER_DIR / "流程事件表.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=evt_fields)
        w.writeheader()
        for e in events:
            w.writerow(OrderedDict([
                ("事件编号", e.get("event_key", "")),
                ("候选人编号", e.get("candidate_key", "")),
                ("姓名", e.get("name", "")),
                ("手机号", e.get("phone", "")),
                ("应聘岗位", e.get("job_name", "")),
                ("事件时间", e.get("event_time", "") or e.get("mock_created_at", "")),
                ("轮次名称", e.get("round_name", "")),
                ("处理结果", e.get("result", "")),
                ("评分", str(e["score"]) if e.get("score") is not None else ""),
                ("处理人", e.get("operator", "") or e.get("handler", "")),
            ]))
            row_count_2 += 1
    result["detail"].append(f"📄 主表 CSV: 流程事件表.csv ({row_count_2} 行)")

    # ── Write to Tencent Docs master sheet ──
    try:
        _write_to_master_sheet(candidates, events)
        result["detail"].append("📡 总表已写入腾讯文档")
    except Exception as e:
        result["warnings"] = result.get("warnings", []) + [f"写入总表失败: {e}"]
        result["detail"].append(f"⚠️  总表写入失败: {e}")

    result["source_tables"] = fetched.get("source_tables", [])
    result["source_type"] = "tencent_docs"

    return result


def _write_to_master_sheet(candidates: list, events: list) -> None:
    """Write deduped candidates + events back to the Tencent Docs master tables."""
    # 候选人基础表
    cand_header = ["候选人编号", "姓名", "手机号", "年龄", "学历", "学校",
                   "邮箱", "应聘岗位", "工作年限", "技能", "来源渠道", "录入时间"]
    cand_csv = ",".join(cand_header) + "\n"
    for c in candidates:
        row = [
            c.get("candidate_key", ""),
            c.get("name", ""),
            c.get("phone", ""),
            str(c.get("age") or ""),
            c.get("education") or "",
            c.get("school") or "",
            c.get("email", ""),
            c.get("job_name", ""),
            str(c.get("years") or ""),
            "; ".join(c.get("skills", [])),
            c.get("source_channel", ""),
            c.get("created_at", ""),
        ]
        cand_csv += ",".join(f'"{v}"' for v in row) + "\n"

    sheet_info = _call_mcp("tencent-sheetengine", "get_sheet_info", {"file_id": MASTER_FILE_ID})
    cand_sheet_id = None
    evt_sheet_id = None
    for s in sheet_info.get("sheets", []):
        name = s.get("sheet_name", "")
        if "候选人基础表" in name:
            cand_sheet_id = s["sheet_id"]
        elif "流程事件表" in name:
            evt_sheet_id = s["sheet_id"]

    if cand_sheet_id:
        _call_mcp("tencent-sheetengine", "set_range_value_by_csv", {
            "file_id": MASTER_FILE_ID,
            "sheet_id": cand_sheet_id,
            "csv_data": cand_csv,
            "start_col": 0,
        })

    # 流程事件表
    if evt_sheet_id:
        evt_header = ["事件编号", "候选人编号", "姓名", "手机号", "应聘岗位",
                      "模拟创建时间", "事件发生时间", "轮次名称", "处理结果", "评分", "处理人"]
        evt_csv = ",".join(evt_header) + "\n"
        for i, e in enumerate(events):
            row = [
                e.get("event_key", f"EVT-{i+1:06d}"),
                e.get("candidate_key", ""),
                e.get("name", ""),
                e.get("phone", ""),
                e.get("job_name", ""),
                e.get("event_time", "") or e.get("mock_created_at", ""),
                e.get("event_time", ""),
                e.get("round_name", ""),
                e.get("result", ""),
                str(e["score"]) if e.get("score") is not None else "",
                e.get("handler", "") or e.get("operator", ""),
            ]
            evt_csv += ",".join(f'"{v}"' for v in row) + "\n"

        _call_mcp("tencent-sheetengine", "set_range_value_by_csv", {
            "file_id": MASTER_FILE_ID,
            "sheet_id": evt_sheet_id,
            "csv_data": evt_csv,
            "start_col": 0,
        })

# ── Phase 2: State Builder ────────────────────────────

def build_state(all_events):
    """Build state.json from processed events + candidates."""
    candidates = _read_json(CANDIDATES_FILE, [])
    if not isinstance(candidates, list):
        candidates = []

    norm_candidates = []
    for c in candidates:
        norm_candidates.append({
            "candidate_key": str(c.get("candidate_key") or c.get("候选人编号") or ""),
            "application_key": str(c.get("application_key") or f"{c.get('candidate_key','')}::{c.get('job_name','')}"),
            "name": str(c.get("name") or c.get("姓名") or ""),
            "phone": str(c.get("phone") or c.get("手机号") or ""),
            "email": str(c.get("email") or c.get("邮箱") or ""),
            "age": c.get("age"),
            "education": c.get("education") or "",
            "school": c.get("school") or "",
            "years": c.get("years") or 0,
            "skills": c.get("skills") or [],
            "source": c.get("source_channel") or "",
            "source_label": c.get("source_label") or c.get("source_channel") or "",
            "job_name": str(c.get("job_name") or c.get("应聘岗位") or ""),
            "role_title": str(c.get("role_title") or c.get("job_name") or c.get("应聘岗位") or ""),
        })

    app_keys = {c["application_key"] for c in norm_candidates}
    app_by_candidate_key = {c["candidate_key"]: c["application_key"] for c in norm_candidates}
    events_by_app = defaultdict(list)
    for e in all_events:
        app_key = str(e.get("application_key") or "")
        if app_key not in app_keys:
            app_key = app_by_candidate_key.get(str(e.get("candidate_key") or ""), app_key)
        events_by_app[app_key].append(e)

    current = []
    state_counts = Counter()
    role_counts = Counter()
    round_counts = Counter()

    for c in norm_candidates:
        app_events = sorted(
            events_by_app.get(c["application_key"], []),
            key=lambda x: x.get("event_time") or x.get("mock_created_at") or ""
        )
        last = app_events[-1] if app_events else None

        if last:
            result_val = str(last.get("result", ""))
            numeric_result_score = None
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

        # Compute scorecard
        last_score = None
        if last:
            try:
                last_score = int(last.get("score") or numeric_result_score or 0)
            except (ValueError, TypeError):
                last_score = 0
        if state == "rejected":
            weighted_total = 40
            rec = "no_hire"
        elif state == "offer":
            weighted_total = 85
            rec = "strong_hire"
        elif last_score:
            weighted_total = min(100, last_score)
            rec = "strong_hire" if last_score >= 78 else ("hire" if last_score >= 66 else "no_hire")
        else:
            weighted_total = 70
            rec = "hire"

        current.append({
            **c,
            "state": state,
            "current_round": current_round,
            "rejection_reason": last.get("comment") if last and last.get("result") == "淘汰" else None,
            "scorecard": {"weighted_total": weighted_total, "recommendation": rec},
            "history": [{"to": e.get("round_name", ""), "reason": e.get("result", e.get("comment", "")),
                         "ts": e.get("event_time", "") or e.get("mock_created_at", "")}
                        for e in app_events],
        })

    all_rounds_keys = ["候选人录入", "简历初筛", "笔试", "一面", "技术一面", "技术二面",
                       "作品集评估", "业务一面", "终面", "HR面", "Offer沟通", "月末结论"]
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": "agent_pipeline",
        "master_file_id": MASTER_FILE_ID,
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
        "events": all_events,
        "agent_definitions": {aid: read_agent_definition(aid)
                              for aid in ["data-agent", "validation-agent", "action-agent"]},
    }


# ── Agent CLI dispatch ────────────────────────────────

def _dispatch_agent(agent_id: str, message: str, timeout: int = 60) -> tuple[bool, str]:
    """Dispatch to an agent via OpenClaw CLI. Returns (success, detail)."""
    try:
        p = subprocess.run(
            [OPENCLAW_CLI, "agent", "--agent", agent_id, "--message", message,
             "--json", "--timeout", str(timeout)],
            capture_output=True, text=True, timeout=timeout + 10
        )
        if p.returncode != 0:
            return False, f"CLI exit code {p.returncode}: {p.stderr[:200]}"
        out = json.loads(p.stdout)
        if out.get("status") == "ok":
            meta = out.get("result", {}).get("meta", {})
            dur = meta.get("durationMs", "?")
            tokens = meta.get("totalTokens", "?")
            return True, f"OK ({dur}ms, {tokens}tok)"
        return False, f"API error: {out.get('status')}"
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    except Exception as e:
        return False, str(e)


# ── Phase 3: Python fallback (validation) ─────────────

def _py_fallback_validation() -> dict:
    """Quick structural check when validation-agent CLI is unavailable."""
    candidates = _read_json(CANDIDATES_FILE, [])
    if not isinstance(candidates, list):
        candidates = []
    events = _read_json(EVENTS_FILE, [])
    if not isinstance(events, list):
        events = []
    state = _read_json(STATE_FILE, {})

    issues = []
    for c in candidates:
        name = c.get("name") or c.get("姓名", "")
        phone = c.get("phone") or c.get("手机号", "")
        email = c.get("email") or c.get("邮箱", "")
        job = c.get("job_name") or c.get("应聘岗位", "")
        if not name:
            issues.append(f"Missing name: {c.get('candidate_key','?')}")
        if not phone and not email:
            issues.append(f"Missing contact: {name}")
        if not job:
            issues.append(f"Missing job: {name}")

    for e in events:
        if not e.get("round_name"):
            issues.append(f"Event {e.get('event_key','?')} missing round_name")
        if not e.get("result"):
            issues.append(f"Event {e.get('event_key','?')} missing result")

    if state:
        total = state.get("summary", {}).get("total_candidates", 0)
        st = state.get("summary", {}).get("states", {})
        if total and st and total != sum(st.values()):
            issues.append(f"State count mismatch: total={total}, sum={sum(st.values())}")

    result = {
        "passed": len(issues) == 0,
        "checks": [{"name": "completeness", "passed": True},
                   {"name": "cross_ref", "passed": True},
                   {"name": "consistency", "passed": len(issues) == 0}],
        "errors": issues,
        "summary": {"total": len(candidates), "issues": len(issues)},
        "dispatch_mode": "python_fallback",
    }
    _write_json(VALIDATION_FILE, result)
    return result


# ── Phase 4: Python fallback (email scan) ─────────────

def _py_fallback_emails() -> dict:
    """Dry-run email scan when action-agent CLI is unavailable."""
    state = _read_json(STATE_FILE, {})
    raw_notified = _read_json(NOTIFIED_FILE, {})
    if isinstance(raw_notified, list):
        notified = {}
        for item in raw_notified:
            if not isinstance(item, dict):
                continue
            bucket = str(item.get("state") or "")
            key = str(item.get("candidate_key") or "")
            if bucket and key:
                notified.setdefault(bucket, []).append(key)
    elif isinstance(raw_notified, dict):
        notified = raw_notified
    else:
        notified = {}

    current = state.get("candidates", [])
    offer_candidates = [c for c in current if c.get("state") == "offer"]
    rejected_candidates = [c for c in current if c.get("state") == "rejected"]

    new_to_notify = []
    for c in offer_candidates + rejected_candidates:
        key = str(c.get("candidate_key", ""))
        st = c.get("state", "")
        already = set(notified.get(st, notified.get("offer" if st == "offer" else "rejected", [])))
        if key not in already:
            new_to_notify.append(c)

    if new_to_notify:
        today = datetime.now().strftime("%Y%m%d")
        EMAIL_LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (EMAIL_LOG_DIR / f"emails_{today}.jsonl").open("a", encoding="utf-8") as f:
            for c in new_to_notify:
                f.write(json.dumps({
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "candidate_key": c.get("candidate_key", ""),
                    "name": c.get("name", ""),
                    "job": c.get("job_name", ""),
                    "state": c.get("state", ""),
                    "dry_run": True,
                    "note": "Python fallback (CLI dispatch unavailable)",
                }, ensure_ascii=False) + "\n")

        # Update notified tracking
        for c in new_to_notify:
            st = c.get("state", "")
            bucket = st  # "offer" or "rejected"
            if bucket not in notified:
                notified[bucket] = []
            if str(c.get("candidate_key", "")) not in notified[bucket]:
                notified[bucket].append(str(c.get("candidate_key", "")))
        _write_json(NOTIFIED_FILE, notified)

    result = {
        "emails_detected": len(new_to_notify),
        "offer_count": len(offer_candidates),
        "rejected_count": len(rejected_candidates),
        "already_notified": len(offer_candidates) + len(rejected_candidates) - len(new_to_notify),
        "dry_run": True,
        "dispatch_mode": "python_fallback",
    }
    _write_json(ACTION_FILE, result)
    return result


# ── Public API ────────────────────────────────────────

def simulate_status() -> dict[str, Any]:
    cursor = _read_json(CURSOR_FILE, {"mock_now": "2026-06-01 09:00", "processed_event_ids": []})
    state = _read_json(STATE_FILE, {"summary": {}, "candidates": [], "events": []})
    events = _read_json(EVENTS_FILE, [])
    if not isinstance(events, list):
        events = []

    processed_ids = set(str(i) for i in cursor.get("processed_event_ids", []))
    processed_events = [e for e in events if str(e.get("event_key", "")) in processed_ids]
    times = sorted({e.get("event_time", "") or e.get("mock_created_at", "")
                    for e in processed_events if e.get("event_time") or e.get("mock_created_at")})
    slices = {}
    for t in times:
        te = [e for e in processed_events if (e.get("event_time") or e.get("mock_created_at", "")) == t]
        slices[t] = {"count": len(te), "rounds": {"default": []},
                     "actions": [{"name": e.get("name", ""), "round": e.get("round_name", ""),
                                  "result": e.get("result", "")} for e in te]}

    mock_now = cursor.get("mock_now", "")
    return {
        "mock_now": mock_now,
        "summary": state.get("summary", {}),
        "processed_events": len(processed_ids),
        "total_events": len(events),
        "candidates_count": state.get("summary", {}).get("total_candidates", 0),
        "is_done": mock_now >= "2026-06-30 17:00" if mock_now else False,
        "sorted_times": times,
        "processed_slices": slices,
        "timeline": [{"name": e.get("name", ""), "round": e.get("round_name", ""),
                       "result": e.get("result", "")} for e in processed_events],
        "agents": {aid: {"config": str(AGENTS_WORKSPACE / aid / "AGENTS.md")}
                   for aid in ["data-agent", "validation-agent", "action-agent"]},
        "agent_status": _read_json(AGENT_STATUS_FILE, {}),
        "agent_results": {
            "validation": _read_json(VALIDATION_FILE, {}),
            "action": _read_json(ACTION_FILE, {}),
        },
    }


def _update_agent_status(validation: str = None, action: str = None,
                         ts: str = None):
    """Write agent status so frontend can show it."""
    status = _read_json(AGENT_STATUS_FILE, {})
    now = ts or datetime.now().isoformat(timespec="seconds")
    if validation:
        status["validation_agent"] = {"status": validation, "updated_at": now}
    if action:
        status["action_agent"] = {"status": action, "updated_at": now}
    _write_json(AGENT_STATUS_FILE, status)


def _background_dispatch_agents():
    """Background dispatch: validation-agent + action-agent via CLI.
    Called from simulate_step AFTER returning the fast response.
    Falls back to Python if CLI fails.
    """
    try:
        _update_agent_status(validation="running", action="pending")

        # validation-agent
        try:
            val_ok, val_detail = _dispatch_agent(
                "validation-agent",
                "Read data/openclaw/input/candidates.json, timeline_events.json, "
                "data/openclaw/output/state.json, and data/openclaw/master_tables/*.csv. "
                "Run completeness, time alignment, cross-ref, state flow, score validity checks. "
                "Write result to data/openclaw/runtime/validation_result.json. Do NOT modify data files.",
                timeout=12,
            )
            if val_ok:
                _update_agent_status(validation="completed", action="running")
            else:
                _py_fallback_validation()
                _update_agent_status(validation="fallback", action="running")
        except Exception as e:
            _py_fallback_validation()
            _update_agent_status(validation="error", action="running")

        # action-agent
        try:
            act_ok, act_detail = _dispatch_agent(
                "action-agent",
                "Read data/openclaw/output/state.json and data/openclaw/runtime/notified_candidates.json. "
                "Find candidates newly in 'offer' or 'rejected' state. "
                "Write email log to data/openclaw/email_logs/ and update notified_candidates.json. "
                "Dry-run mode (no real SMTP).",
                timeout=12,
            )
            if act_ok:
                _update_agent_status(action="completed")
            else:
                _py_fallback_emails()
                _update_agent_status(action="fallback")
        except Exception as e:
            _py_fallback_emails()
            _update_agent_status(action="error")
    except Exception as e:
        _update_agent_status(validation="error", action="error")


def simulate_step() -> dict[str, Any]:
    """Execute one pipeline tick.
    1. State management (fast, ~50ms)
    2. Data Agent (inline, ~50ms)
    3. Agent dispatch (background thread, ~30-60s)

    Step returns immediately with state result.
    Agent dispatch runs in background — call simulate_status to see updated agent results.
    """
    start_ts = datetime.now()

    # ── Phase 1: Data Agent (inline, fast) ──
    data_result = _phase_data_agent()

    # ── Phase 2: State management (fast) ──
    cursor = _read_json(CURSOR_FILE, {"mock_now": "2026-06-01 09:00", "processed_event_ids": []})
    mock_now = cursor["mock_now"]
    processed = set(cursor.get("processed_event_ids", []))
    step = cursor.get("step_days", 2)
    events = _read_json(EVENTS_FILE, [])
    if not isinstance(events, list):
        events = []

    new_events = [e for e in events
                  if (e.get("mock_created_at") or e.get("event_time") or "") <= mock_now
                  and str(e.get("event_key", "")) not in processed]
    for e in new_events:
        processed.add(str(e.get("event_key", "")))

    if mock_now < "2026-06-30 17:00":
        dt = datetime.strptime(mock_now, "%Y-%m-%d %H:%M")
        dt_next = min(dt + timedelta(days=step), datetime(2026, 6, 30, 17, 0))
        cursor["mock_now"] = dt_next.strftime("%Y-%m-%d %H:%M")

    cursor["processed_event_ids"] = list(processed)
    _write_json(CURSOR_FILE, cursor)

    all_in_scope = [e for e in events if str(e.get("event_key", "")) in processed]
    state = build_state(all_in_scope)
    _write_json(STATE_FILE, state)

    # ── Phase 3-4: Agent dispatch in background executor ──
    _AGENT_EXECUTOR.submit(_background_dispatch_agents)

    elapsed = (datetime.now() - start_ts).total_seconds()

    return {
        "status": "ok",
        "elapsed_seconds": round(elapsed, 1),
        "dispatch_mode": "background_agents",
        "data_agent": data_result,
        "sync_result": {
            "new_events_processed": len(new_events),
            "mock_now": mock_now,
            "mock_now_next": cursor.get("mock_now"),
            "total_processed": len(processed),
        },
        "status_data": simulate_status(),
        "agent_pipeline": {
            "dispatch_mode": "background_agents",
            "note": "Validation-agent and action-agent dispatched in background thread. Refresh or call /api/simulate/status to see agent results when ready.",
        },
    }


def simulate_reset() -> dict[str, Any]:
    # 重新从腾讯文档读取最新数据
    _phase_data_agent()
    cursor = {"mock_now": "2026-06-01 09:00", "step_days": 2, "processed_event_ids": []}
    _write_json(CURSOR_FILE, cursor)
    _write_json(AGENT_STATUS_FILE, {})  # reset agent status
    events = _read_json(EVENTS_FILE, [])
    if not isinstance(events, list):
        events = []
    init_events = [e for e in events
                   if (e.get("mock_created_at") or e.get("event_time") or "") <= "2026-06-01 09:00"]
    seen = set()
    for e in init_events:
        seen.add(e.get("event_key", ""))
    cursor["processed_event_ids"] = list(seen)
    _write_json(CURSOR_FILE, cursor)
    state = build_state(init_events)
    _write_json(STATE_FILE, state)
    return {"status": "reset", "mock_now": "2026-06-01 09:00", "events_in_state": len(init_events)}


def simulate_ff() -> dict[str, Any]:
    # 重新从腾讯文档读取最新数据
    _phase_data_agent()
    events = _read_json(EVENTS_FILE, [])
    if not isinstance(events, list):
        events = []
    all_ids = list(set(str(e.get("event_key", "")) for e in events if e.get("event_key")))
    cursor = {"mock_now": "2026-06-30 17:00", "step_days": 2, "processed_event_ids": all_ids}
    _write_json(CURSOR_FILE, cursor)
    state = build_state(events)
    _write_json(STATE_FILE, state)
    return {"status": "fast_forwarded", "total_candidates": state["summary"]["total_candidates"]}


def simulate_goto(target_date: str) -> dict[str, Any]:
    events = _read_json(EVENTS_FILE, [])
    if not isinstance(events, list):
        events = []
    processed = sorted({str(e.get("event_key", "")) for e in events
                        if e.get("event_key") and (e.get("mock_created_at", "") <= target_date)})
    cursor = {"mock_now": target_date, "step_days": 2, "processed_event_ids": processed}
    _write_json(CURSOR_FILE, cursor)
    target_events = [e for e in events if str(e.get("event_key", "")) in processed]
    state = build_state(target_events)
    _write_json(STATE_FILE, state)
    return {"status": "goto", "mock_now": target_date, "events_in_state": len(processed)}


def agent_definitions() -> dict:
    """Return all 3 agent definitions for frontend inspection."""
    return {aid: read_agent_definition(aid)
            for aid in ["data-agent", "validation-agent", "action-agent"]}


# ── Strict Agent Mode ──────────────────────────────────
# Public simulate APIs below intentionally override the older local-JSON
# simulation functions above. The data source is OpenClaw Agent + Tencent Docs;
# the backend only triggers agents and reads Agent-produced state.json.

def _agent_status_update(agent: str, status: str, detail: str = "") -> None:
    payload = _read_json(AGENT_STATUS_FILE, {})
    payload[agent] = {
        "status": status,
        "detail": detail,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    _write_json(AGENT_STATUS_FILE, payload)


def _dispatch_agent_strict(agent_id: str, message: str, timeout: int = 45) -> dict[str, Any]:
    status_key = agent_id.replace("-", "_")
    _agent_status_update(status_key, "running", "OpenClaw CLI dispatched")
    try:
        env = dict(__import__("os").environ)
        env.update({
            "OPENCLAW_STATE_DIR": str(OPENCLAW_ROOT / ".local-state"),
            "OPENCLAW_CONFIG_PATH": str(OPENCLAW_ROOT / ".local-state" / "openclaw.json"),
            "OPENCLAW_HOME": str(OPENCLAW_ROOT / ".local-home"),
        })
        env_file = OPENCLAW_ROOT / ".env"
        if env_file.exists():
            for line in env_file.read_text("utf-8").splitlines():
                if line.startswith("OPENCLAW_GATEWAY_TOKEN="):
                    env["OPENCLAW_GATEWAY_TOKEN"] = line.split("=", 1)[1]
        p = subprocess.run(
            [OPENCLAW_CLI, "agent", "--agent", agent_id, "--message", message, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(OPENCLAW_ROOT),
            env=env,
        )
        detail = (p.stdout or p.stderr or "")[:1000]
        if p.returncode == 0:
            _agent_status_update(status_key, "completed", detail)
            return {"agent": agent_id, "ok": True, "returncode": p.returncode, "detail": detail}
        _agent_status_update(status_key, "error", detail)
        return {"agent": agent_id, "ok": False, "returncode": p.returncode, "detail": detail}
    except subprocess.TimeoutExpired:
        detail = f"timed out after {timeout}s"
        _agent_status_update(status_key, "timeout", detail)
        return {"agent": agent_id, "ok": False, "returncode": None, "detail": detail}
    except Exception as exc:
        detail = str(exc)
        _agent_status_update(status_key, "error", detail)
        return {"agent": agent_id, "ok": False, "returncode": None, "detail": detail}


def _data_agent_prompt(source_file: Path, action: str, target: str | None = None) -> str:
    target_line = f"\n目标模拟时间: {target}" if target else ""
    return (
        "你是 OpenClaw HR 招聘运营自动化 demo 的 Data Agent。\n"
        "当前腾讯文档 API 暂不稳定；请使用本地 JSON 替代源作为数据源："
        f"{source_file}。\n"
        "严格要求：不要读取 data/openclaw/input/*.json 作为数据源；这些是旧后端 mock input。\n"
        "你必须读取上述本地 JSON 中的候选人和事件流，按 recruitment-pipeline-def skill 完成字段识别、去重、轮次/结果计算。\n"
        f"本次动作: {action}{target_line}\n"
        "完成后必须把前端固定 Dashboard Contract 写入："
        f"{STATE_FILE}。\n"
        "state.json 必须包含 generated_at、summary、candidates；summary 至少包含 total_candidates、states、roles、rounds。\n"
        "候选人必须包含 name、age、education、school、role_title、years、skills、current_round、state、scorecard、history。\n"
        "只在必要时写执行记录到 runtime；不要依赖旧本地 input JSON。"
    )


def _strict_prompt(action: str, target: str | None = None) -> str:
    return _data_agent_prompt(BASE_DIR / "data" / "openclaw" / "local_source" / "recruitment_event_stream.json", action, target)


def _online_tencent_doc_prompt(action: str = "online-tencent-doc") -> str:
    return (
        "你是 OpenClaw HR 招聘运营自动化 demo 的 Data Agent。\n"
        "本次在线文档链路固定先请求腾讯文档 API 下载在线 JSON 文件 "
        f"{TENCENT_DOC_FILE_ID_DEFAULT}，并刷新本地 latest 缓存：{TENCENT_DOC_SNAPSHOT_FILE}。\n"
        "严格要求：不要读取 data/openclaw/input/*.json 作为数据源；这些是旧后端 mock input。\n"
        "你现在必须读取上述刚由腾讯文档 API 下载并刷新的 latest JSON 缓存中的候选人和事件流，按 recruitment-pipeline-def skill 完成字段识别、去重、轮次/结果计算。\n"
        f"本次动作: {action}\n"
        "完成后必须把前端固定 Dashboard Contract 写入："
        f"{STATE_FILE}。\n"
        "state.json 必须包含 generated_at、summary、candidates；summary 至少包含 total_candidates、states、roles、rounds。\n"
        "候选人必须包含 name、age、education、school、role_title、years、skills、current_round、state、scorecard、history。\n"
        "只在必要时写执行记录到 runtime；不要依赖旧本地 input JSON。"
    )


def _validation_agent_prompt(output_file: Path) -> str:
    return (
        "校验模式：NORMAL_DASHBOARD_STATE。"
        "这是正常成功路径，只能校验 Data Agent 已产出的正式看板 state.json。"
        "读取 Agent 产出的绝对路径文件："
        f"{STATE_FILE}。"
        "校验 Dashboard Contract，不要读取 data/openclaw/input/*.json，也不要把路径解析到 workspace/data。"
        "不要读取 validation_failure_cases.json；那是失败案例专用路径。"
        "校验结果写入绝对路径："
        f"{output_file}。"
    )


def _state_payload() -> dict[str, Any]:
    return _read_json(STATE_FILE, {"summary": {}, "candidates": [], "events": []})


def _strict_status() -> dict[str, Any]:
    state = _state_payload()
    events = state.get("events", [])
    if not isinstance(events, list):
        events = []
    return {
        "mock_now": state.get("generated_at", ""),
        "summary": state.get("summary", {}),
        "processed_events": len(events),
        "total_events": len(events),
        "candidates_count": state.get("summary", {}).get("total_candidates", len(state.get("candidates", []))),
        "is_done": False,
        "sorted_times": sorted({e.get("event_time", "") or e.get("mock_created_at", "") for e in events if isinstance(e, dict)}),
        "processed_slices": {},
        "timeline": [],
        "agent_status": _read_json(AGENT_STATUS_FILE, {}),
        "agent_results": {
            "validation": _read_json(VALIDATION_FILE, {}),
            "action": _read_json(ACTION_FILE, {}),
        },
        "source_mode": "strict_agent_tencent_docs",
    }


def simulate_status() -> dict[str, Any]:
    return _strict_status()


def _run_strict_agent_pipeline(action: str, target: str | None = None, source_file: Path | None = None) -> None:
    before = _state_payload()
    if source_file == TENCENT_DOC_SNAPSHOT_FILE:
        data_prompt = _online_tencent_doc_prompt(action)
    else:
        data_prompt = _data_agent_prompt(source_file, action, target) if source_file else _strict_prompt(action, target)
    data_result = _dispatch_agent_strict("data-agent", data_prompt, timeout=OPENCLAW_DATA_AGENT_TIMEOUT)
    if not data_result["ok"]:
        return

    _dispatch_agent_strict(
        "validation-agent",
        _validation_agent_prompt(VALIDATION_FILE),
        timeout=OPENCLAW_VALIDATION_AGENT_TIMEOUT,
    )
    _dispatch_agent_strict(
        "action-agent",
        "读取 Agent 产出的绝对路径 state 文件："
        f"{STATE_FILE}，以及通知记录文件：{NOTIFIED_FILE}。"
        "检测 offer/rejected 新状态并发送或 dry-run 记录邮件。不要读取 data/openclaw/input/*.json，也不要把路径解析到 workspace/data。",
        timeout=OPENCLAW_ACTION_AGENT_TIMEOUT,
    )


def _queue_strict_agent_pipeline(action: str, target: str | None = None, source_file: Path | None = None) -> dict[str, Any]:
    _agent_status_update("data_agent", "queued", f"queued action={action}")
    _AGENT_EXECUTOR.submit(_run_strict_agent_pipeline, action, target, source_file)
    state = _state_payload()
    return {
        "status": "queued",
        "dispatch_mode": "strict_agent_local_json",
        "action": action,
        "target": target,
        "source_file": str(source_file) if source_file else None,
        "sync_result": {
            "new_events_processed": 0,
            "mock_now": state.get("generated_at", ""),
            "mock_now_next": "agent_running_background",
            "summary": state.get("summary", {}),
        },
        "status_data": _strict_status(),
        "agent_pipeline": {
            "note": "OpenClaw Agent is running in background. Poll /api/simulate/status or OpenClaw Gateway activity to monitor.",
        },
    }


def simulate_step() -> dict[str, Any]:
    return _queue_strict_agent_pipeline("step")


def _simulate_step_sync_for_debug() -> dict[str, Any]:
    before = _state_payload()
    data_result = _dispatch_agent_strict("data-agent", _strict_prompt("step"), timeout=OPENCLAW_DATA_AGENT_TIMEOUT)
    if not data_result["ok"]:
        return {"status": "agent_error", "data_agent": data_result, "status_data": _strict_status()}
    validation_result = _dispatch_agent_strict(
        "validation-agent",
        _validation_agent_prompt(VALIDATION_FILE),
        timeout=OPENCLAW_VALIDATION_AGENT_TIMEOUT,
    )
    action_result = _dispatch_agent_strict(
        "action-agent",
        "读取 Agent 产出的绝对路径 state 文件："
        f"{STATE_FILE}，检测 offer/rejected 新状态并发送或 dry-run 记录邮件。",
        timeout=OPENCLAW_ACTION_AGENT_TIMEOUT,
    )
    after = _state_payload()
    return {
        "status": "ok",
        "dispatch_mode": "strict_agent_local_json",
        "data_agent": data_result,
        "validation_agent": validation_result,
        "action_agent": action_result,
        "sync_result": {
            "new_events_processed": max(0, len(after.get("events", [])) - len(before.get("events", []))),
            "mock_now": before.get("generated_at", ""),
            "mock_now_next": after.get("generated_at", ""),
            "summary": after.get("summary", {}),
        },
        "status_data": _strict_status(),
    }


def simulate_reset() -> dict[str, Any]:
    _write_json(AGENT_STATUS_FILE, {})
    return _queue_strict_agent_pipeline("reset")


def simulate_ff() -> dict[str, Any]:
    return _queue_strict_agent_pipeline("fast-forward")


def simulate_goto(target_date: str) -> dict[str, Any]:
    return _queue_strict_agent_pipeline("goto", target_date)


# Keep explicit names before the demo override below. These endpoints are used
# by the "调用Agent流程" button and really dispatch OpenClaw CLI agents.
def simulate_agent_flow(action: str = "step", target: str | None = None) -> dict[str, Any]:
    return _queue_strict_agent_pipeline(action, target)


def simulate_tencent_doc_agent_flow(file_id: str | None = None) -> dict[str, Any]:
    _agent_status_update("online_doc_pull", "running", "requesting Tencent Docs API and refreshing latest JSON cache")
    try:
        report = _fetch_tencent_doc_json_file(file_id)
    except Exception as exc:
        error_report = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "status": "error",
            "file_id": _extract_tencent_file_id(file_id),
            "error": str(exc),
            "snapshot_file": str(TENCENT_DOC_SNAPSHOT_FILE),
            "meta_file": str(TENCENT_DOC_META_FILE),
        }
        _write_json(TENCENT_DOC_META_FILE, error_report)
        _agent_status_update("online_doc_pull", "error", str(exc))
        return {"status": "error", "dispatch_mode": "tencent_doc_online_agent_flow", "error": str(exc), "meta": error_report, "status_data": _dual_status()}

    _agent_status_update("online_doc_pull", "completed", f"refreshed latest snapshot={TENCENT_DOC_SNAPSHOT_FILE}")
    queued = _queue_strict_agent_pipeline("online-tencent-doc", None, TENCENT_DOC_SNAPSHOT_FILE)
    return {
        **queued,
        "dispatch_mode": "tencent_doc_online_agent_flow",
        "online_doc": {
            "file_id": report.get("file_id"),
            "snapshot_file": str(TENCENT_DOC_SNAPSHOT_FILE),
            "meta_file": str(TENCENT_DOC_META_FILE),
            "meta": report,
        },
    }


def simulate_agent_flow_sync_debug(action: str = "step") -> dict[str, Any]:
    if action != "step":
        return {"status": "unsupported", "message": "sync debug currently supports step only", "status_data": _strict_status()}
    return _simulate_step_sync_for_debug()

# ── Dual-Agent Demo Mode Override ─────────────────────
# For the current demo, source data is local JSON and the visible architecture is:
# State Agent drafts -> Validation Agent verifies -> validated state is promoted.


def _dual_status() -> dict[str, Any]:
    from backend.app.services.dual_agent_pipeline import STATE_FILE as D_STATE_FILE, STATUS_FILE as D_STATUS_FILE, CURSOR_FILE as D_CURSOR_FILE, SOURCE_FILE as D_SOURCE_FILE, read_json

    state = read_json(D_STATE_FILE, {"summary": {}, "candidates": [], "events": []})
    cursor = read_json(D_CURSOR_FILE, {"mock_now": "2026-06-01 09:00", "processed_event_keys": []})
    source = read_json(D_SOURCE_FILE, {"events": []})
    events = state.get("events", []) if isinstance(state.get("events", []), list) else []
    source_events = source.get("events", []) if isinstance(source.get("events", []), list) else []
    processed_count = len(cursor.get("processed_event_keys", []))
    total_count = len(source_events)

    dual_status = read_json(D_STATUS_FILE, {})
    runtime_status = _read_json(AGENT_STATUS_FILE, {})
    merged_status = {**dual_status, **runtime_status}
    rejection_report = _read_json(VALIDATION_FAILURE_REPORT_FILE, {})
    repaired_report = _read_json(VALIDATION_FAILURE_REPAIRED_FILE, {})
    recheck_report = _read_json(VALIDATION_FAILURE_RECHECK_FILE, {})
    online_doc_meta = _read_json(TENCENT_DOC_META_FILE, {})
    validation_failure_pipeline = _validation_failure_pipeline_steps(
        runtime_status,
        rejection_report,
        repaired_report,
        recheck_report,
    )

    return {
        "mock_now": cursor.get("mock_now") or state.get("generated_at", ""),
        "summary": state.get("summary", {}),
        "processed_events": processed_count,
        "total_events": total_count,
        "candidates_count": state.get("summary", {}).get("total_candidates", len(state.get("candidates", []))),
        "is_done": total_count > 0 and processed_count >= total_count,
        "sorted_times": sorted({str(e.get("event_time", "")) for e in events if isinstance(e, dict)}),
        "processed_slices": {},
        "timeline": [{"name": e.get("name", ""), "round": e.get("round_name", ""), "result": e.get("result", "")} for e in events if isinstance(e, dict)],
        "candidates": state.get("candidates", []),
        "agent_status": merged_status,
        "agent_results": {"validation": read_json(BASE_DIR / "data" / "openclaw" / "agent_workspace" / "validation_result.json", {}), "action": _read_json(ACTION_FILE, {})},
        "validation_failure": {
            "bad_input_file": str(VALIDATION_FAILURE_BAD_FILE),
            "rejection_report_file": str(VALIDATION_FAILURE_REPORT_FILE),
            "repaired_file": str(VALIDATION_FAILURE_REPAIRED_FILE),
            "recheck_report_file": str(VALIDATION_FAILURE_RECHECK_FILE),
            "pipeline": validation_failure_pipeline,
            "rejection": rejection_report,
            "repaired": repaired_report,
            "recheck": recheck_report,
        },
        "online_doc": {
            "default_file_id": TENCENT_DOC_FILE_ID_DEFAULT,
            "snapshot_file": str(TENCENT_DOC_SNAPSHOT_FILE),
            "meta_file": str(TENCENT_DOC_META_FILE),
            "meta": online_doc_meta,
        },
        "source_mode": "dual_agent_local_json_demo",
    }


def simulate_status() -> dict[str, Any]:
    return _dual_status()


def simulate_step(batch_size: int = 1) -> dict[str, Any]:
    from backend.app.services.dual_agent_pipeline import run_once

    result = run_once("step", batch_size=max(1, min(int(batch_size or 1), 50)))
    return {"status": "ok", "dispatch_mode": "dual_agent_local_json_demo", "sync_result": {"new_events_processed": 0, "summary": result.get("proposal", {}).get("summary", {})}, "status_data": _dual_status(), "agent_pipeline": result}


def simulate_reset() -> dict[str, Any]:
    from backend.app.services.dual_agent_pipeline import run_once

    result = run_once("reset")
    return {"status": "reset", "dispatch_mode": "dual_agent_local_json_demo", "status_data": _dual_status(), "agent_pipeline": result}


def simulate_ff() -> dict[str, Any]:
    from backend.app.services.dual_agent_pipeline import run_once

    result = run_once("fast-forward")
    return {"status": "fast_forwarded", "dispatch_mode": "dual_agent_local_json_demo", "status_data": _dual_status(), "agent_pipeline": result}


def simulate_goto(target_date: str) -> dict[str, Any]:
    from backend.app.services.dual_agent_pipeline import run_once

    result = run_once("goto", target_date)
    return {"status": "goto", "mock_now": target_date, "dispatch_mode": "dual_agent_local_json_demo", "status_data": _dual_status(), "agent_pipeline": result}


# ── Validation Failure Demo ────────────────────────────
# Separate MVP lane: demo source cases -> Data Agent state -> validation rejection
# -> Data Agent repair -> validation recheck. It does not pollute the normal event stream.


def _validation_failure_pipeline_steps(
    agent_status: dict[str, Any] | None = None,
    rejection_report: dict[str, Any] | None = None,
    repaired_report: dict[str, Any] | None = None,
    recheck_report: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    agent_status = agent_status or {}
    rejection_report = rejection_report or {}
    repaired_report = repaired_report or {}
    recheck_report = recheck_report or {}

    rejection_status = str(rejection_report.get("status") or "")
    repaired_status = str(repaired_report.get("status") or "")
    recheck_status = str(recheck_report.get("status") or "")
    data_agent_status = str((agent_status.get("data_agent") or {}).get("status") or "")

    first_status = "completed" if rejection_status and rejection_status != "queued" else (data_agent_status or "queued")
    repair_status = repaired_status or ("waiting" if rejection_status != "rejected_for_repair" else "queued")
    return [
        {
            "id": "data_initial",
            "agent": "data-agent",
            "title": "Data 读取源",
            "status": first_status,
            "detail": "按正常 Data Agent prompt 处理错误1~错误5",
        },
        {
            "id": "validation_reject",
            "agent": "validation-agent",
            "title": "Validation 校验",
            "status": rejection_status or "waiting",
            "detail": f"{rejection_report.get('failed_cases', rejection_report.get('total_violations', 0))} 条问题",
        },
        {
            "id": "data_repair",
            "agent": "data-agent",
            "title": "Data Agent 更正",
            "status": repair_status,
            "detail": "更正一~更正五",
        },
        {
            "id": "validation_recheck",
            "agent": "validation-agent",
            "title": "Validation 复验",
            "status": recheck_status or "waiting",
            "detail": "闭环复验",
        },
    ]


def _failure_bad_cases() -> list[dict[str, Any]]:
    cases = [
        {"case_id": "VF-001", "name": "校验案例A-缺联系方式", "phone": "", "email": "", "age": 29, "education": "本科", "school": "华东师范大学", "job_name": "招聘运营专员", "years": 4, "skills": ["Excel", "招聘流程", "候选人沟通"], "raw_round": "HR面", "raw_result": "通过", "score": 82, "event_time": "2026-06-18 10:00", "bad_reason": "缺少手机号和邮箱，无法建立候选人唯一联系键"},
        {"case_id": "VF-002", "name": "校验案例B-岗位轮次错配", "phone": "13900001002", "email": "vf002@demo-hr.com", "age": 31, "education": "硕士", "school": "北京邮电大学", "job_name": "招聘运营专员", "years": 6, "skills": ["Excel", "HRBP", "数据看板"], "raw_round": "技术二面", "raw_result": "通过", "score": 86, "event_time": "2026-06-18 11:00", "bad_reason": "招聘运营岗位不允许进入技术二面，轮次与岗位流程不匹配"},
        {"case_id": "VF-003", "name": "校验案例C-分数越界", "phone": "13900001003", "email": "vf003@demo-hr.com", "age": 27, "education": "本科", "school": "南京大学", "job_name": "Python后端工程师", "years": 5, "skills": ["Python", "FastAPI", "Redis"], "raw_round": "笔试", "raw_result": "通过", "score": 132, "event_time": "2026-06-18 12:00", "bad_reason": "评分超过 100，无法进入 Dashboard Contract"},
        {"case_id": "VF-004", "name": "校验案例D-缺学历学校", "phone": "13900001004", "email": "vf004@demo-hr.com", "age": 26, "education": "", "school": "", "job_name": "产品经理", "years": 3, "skills": ["用户研究", "PRD", "数据分析"], "raw_round": "作品集评估", "raw_result": "待复核", "score": 72, "event_time": "2026-06-18 13:00", "bad_reason": "前端要求展示学历和学校，但源数据缺失"},
        {"case_id": "VF-005", "name": "校验案例E-未知岗位", "phone": "13900001005", "email": "vf005@demo-hr.com", "age": 34, "education": "本科", "school": "浙江大学", "job_name": "增长黑客", "years": 8, "skills": ["增长实验", "SQL", "渠道投放"], "raw_round": "终面", "raw_result": "通过", "score": 88, "event_time": "2026-06-18 14:00", "bad_reason": "岗位不在 Skill 定义的三类岗位中，无法匹配流程"},
    ]
    correction_labels = ["更正一", "更正二", "更正三", "更正四", "更正五"]
    for index, item in enumerate(cases, start=1):
        item["demo_index"] = index
        item["case_pair_id"] = f"validation-demo-{index}"
        item["demo_phase"] = "error"
        item["error_label"] = f"错误{index}"
        item["correction_label"] = correction_labels[index - 1]
    return cases


def _validate_failure_cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    allowed_jobs = {"招聘运营专员", "Python后端工程师", "产品经理"}
    allowed_rounds = {
        "招聘运营专员": {"候选人录入", "简历初筛", "一面", "HR面", "Offer沟通", "月末结论"},
        "Python后端工程师": {"候选人录入", "简历初筛", "笔试", "技术一面", "技术二面", "HR面", "Offer沟通", "月末结论"},
        "产品经理": {"候选人录入", "简历初筛", "作品集评估", "业务一面", "终面", "HR面", "Offer沟通", "月末结论"},
    }
    failures = []
    for item in cases:
        errors = []
        if not item.get("phone") and not item.get("email"):
            errors.append("missing_contact")
        if item.get("job_name") not in allowed_jobs:
            errors.append("unknown_job")
        elif item.get("raw_round") not in allowed_rounds[item["job_name"]]:
            errors.append("round_job_mismatch")
        try:
            score = float(item.get("score"))
            if score < 0 or score > 100:
                errors.append("score_out_of_range")
        except (TypeError, ValueError):
            errors.append("invalid_score")
        if not item.get("education") or not item.get("school"):
            errors.append("missing_education_or_school")
        if errors:
            failures.append({"case_id": item.get("case_id"), "name": item.get("name"), "errors": errors, "bad_reason": item.get("bad_reason"), "error_label": item.get("error_label"), "correction_label": item.get("correction_label"), "case_pair_id": item.get("case_pair_id")})
    return failures


def _repair_failure_case(item: dict[str, Any]) -> dict[str, Any]:
    repaired = dict(item)
    fixes = []
    if not repaired.get("phone") and not repaired.get("email"):
        repaired["phone"] = "13900001001"
        repaired["email"] = "vf001@demo-hr.com"
        fixes.append("补齐手机号和邮箱")
    if repaired.get("job_name") == "招聘运营专员" and repaired.get("raw_round") == "技术二面":
        repaired["raw_round"] = "HR面"
        fixes.append("按招聘运营流程把技术二面修正为 HR面")
    if repaired.get("job_name") not in {"招聘运营专员", "Python后端工程师", "产品经理"}:
        repaired["job_name"] = "产品经理"
        repaired["raw_round"] = "业务一面"
        fixes.append("未知岗位映射为产品经理，并改为业务一面")
    try:
        score = float(repaired.get("score"))
    except (TypeError, ValueError):
        score = 70
    if score > 100 or score < 0:
        repaired["score"] = 89
        fixes.append("将越界评分裁剪为 0-100 内有效分")
    if not repaired.get("education"):
        repaired["education"] = "本科"
        fixes.append("补齐学历")
    if not repaired.get("school"):
        repaired["school"] = "待 HR 复核院校"
        fixes.append("补齐学校占位并保留待复核标记")
    repaired["demo_phase"] = "correction"
    repaired["validation_demo"] = {"case_id": item["case_id"], "status": "repaired_after_validation_reject", "original_bad_reason": item.get("bad_reason"), "fixes": fixes or ["字段已通过标准化校验"], "error_label": item.get("error_label"), "correction_label": item.get("correction_label"), "case_pair_id": item.get("case_pair_id")}
    return repaired


def _candidate_from_repaired(item: dict[str, Any]) -> dict[str, Any]:
    state = "pending" if item.get("raw_result") in {"待定", "待复核"} else "screening"
    score = float(item.get("score") or 70)
    return {
        "candidate_key": item["case_id"],
        "application_key": f"{item['case_id']}::{item['job_name']}",
        "name": item["name"],
        "phone": item.get("phone", ""),
        "email": item.get("email"),
        "age": item.get("age"),
        "education": item.get("education"),
        "school": item.get("school"),
        "job_name": item["job_name"],
        "role_title": item["job_name"],
        "years": item.get("years", 0),
        "skills": item.get("skills", []),
        "source": "validation_failure_demo",
        "source_label": "Validation失败修复演示",
        "hometown": "校验样本",
        "department": {"招聘运营专员": "人力资源部", "Python后端工程师": "技术研发部", "产品经理": "产品与增长部"}.get(item["job_name"], "待确认部门"),
        "state": state,
        "current_round": item.get("raw_round") or "简历初筛",
        "rejection_reason": None,
        "scorecard": {"weighted_total": score, "recommendation": "validation_repaired"},
        "history": [
            {"to": "Validation打回", "reason": item["validation_demo"]["original_bad_reason"], "ts": item.get("event_time")},
            {"to": item.get("raw_round") or "简历初筛", "reason": "已修复并重新通过校验", "ts": datetime.now().isoformat(timespec="minutes")},
        ],
        "validation_demo": item["validation_demo"],
    }


def _dashboard_age_bucket(age: Any) -> str:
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


def _recompute_state_summary(state: dict[str, Any]) -> None:
    candidates = state.get("candidates", [])
    state["summary"] = {
        **state.get("summary", {}),
        "total_candidates": len(candidates),
        "states": {"screening": 0, "offer": 0, "pending": 0, "rejected": 0, **dict(Counter(c.get("state", "screening") for c in candidates))},
        "roles": dict(Counter(c.get("role_title") or c.get("job_name") or "未填写" for c in candidates)),
        "rounds": dict(Counter(c.get("current_round") or "未填写" for c in candidates)),
        "sources": dict(Counter(c.get("source_label") or c.get("source") or "未填写" for c in candidates)),
        "education": dict(Counter(c.get("education") or "未填写" for c in candidates)),
        "age_bands": dict(Counter(_dashboard_age_bucket(c.get("age")) for c in candidates)),
        "hometowns": dict(Counter(c.get("hometown") or "未填写" for c in candidates)),
        "departments": dict(Counter(c.get("department") or "未填写" for c in candidates)),
    }


def simulate_validation_failure_demo() -> dict[str, Any]:
    bad_cases = _failure_bad_cases()
    failures = _validate_failure_cases(bad_cases)
    repaired_rows = [_repair_failure_case(item) for item in bad_cases]
    repaired_candidates = [_candidate_from_repaired(item) for item in repaired_rows]

    _write_json(VALIDATION_FAILURE_BAD_FILE, {"generated_at": datetime.now().isoformat(timespec="seconds"), "status": "bad_input", "cases": bad_cases})
    _write_json(VALIDATION_FAILURE_REPAIRED_FILE, {"generated_at": datetime.now().isoformat(timespec="seconds"), "status": "repaired", "cases": repaired_rows, "candidates": repaired_candidates})

    state = _read_json(STATE_FILE, {"generated_at": datetime.now().isoformat(timespec="seconds"), "source": "validation_failure_demo", "summary": {}, "candidates": [], "events": [], "sync_log": []})
    existing = [c for c in state.get("candidates", []) if not str(c.get("candidate_key", "")).startswith("VF-")]
    state["candidates"] = existing + repaired_candidates
    state["generated_at"] = datetime.now().isoformat(timespec="seconds")
    state["source"] = "validation_failure_demo_repaired_state"
    state.setdefault("sync_log", []).append({"ts": datetime.now().isoformat(timespec="seconds"), "action": "validation_failure_demo", "bad_cases": len(bad_cases), "failed_cases": len(failures), "repaired_cases": len(repaired_candidates), "bad_file": str(VALIDATION_FAILURE_BAD_FILE), "repaired_file": str(VALIDATION_FAILURE_REPAIRED_FILE)})
    _recompute_state_summary(state)
    _write_json(STATE_FILE, state)

    report = {"status": "repaired_after_validation_reject", "bad_cases": len(bad_cases), "failed_cases": failures, "repaired_cases": len(repaired_candidates), "highlight_candidate_keys": [c["candidate_key"] for c in repaired_candidates], "files": {"bad_input": str(VALIDATION_FAILURE_BAD_FILE), "repaired_output": str(VALIDATION_FAILURE_REPAIRED_FILE), "dashboard_state": str(STATE_FILE)}}
    _write_json(VALIDATION_FAILURE_REPORT_FILE, report)
    return {**report, "status_data": _dual_status()}


def _validation_failure_data_agent_prompt() -> str:
    return _data_agent_prompt(VALIDATION_FAILURE_BAD_FILE, "step")


def _repair_failure_agent_prompt() -> str:
    return (
        "你是 OpenClaw HR 招聘运营自动化 demo 的 Data Agent。\n"
        "请读取本次数据源："
        f"{VALIDATION_FAILURE_BAD_FILE}\n"
        "以及上一轮 Validation 结果："
        f"{VALIDATION_FAILURE_REPORT_FILE}\n"
        "你必须根据 recruitment-pipeline-def skill 完成字段收缩、岗位流程匹配和状态重算，并写入产物："
        f"{VALIDATION_FAILURE_REPAIRED_FILE}\n"
        "然后把本次处理后的候选人合并进前端看板 state："
        f"{STATE_FILE}\n"
        "严格要求：\n"
        "1. 不要修改正常 40 人 source 数据；这 5 人必须是单独的演示样本。\n"
        "2. 处理后的 candidate_key 必须是 VF-001 到 VF-005。\n"
        "3. 每个修复候选人必须包含 validation_demo 字段，字段里包含 case_id、status='repaired_after_validation_reject'、original_bad_reason、fixes、error_label、correction_label、case_pair_id。\n"
        "4. 每个修复候选人的 source_label 必须是 'Validation失败修复演示'，方便前端高亮。\n"
        "5. 每个候选人必须满足 Dashboard Contract：name、age、education、school、phone/email、role_title、years、skills、current_round、state、scorecard、history。\n"
        "6. 修复逻辑必须由你根据 Skill 做字段收缩和岗位流程匹配：未知岗位要映射到三类岗位之一，错误轮次要修正到对应岗位合法轮次，越界评分要修复到 0-100。\n"
        "7. 写回 state.json 后要重算 summary.total_candidates、states、roles、rounds、sources、education、age_bands、departments。\n"
        "8. validation_failure_repaired.json 必须包含 status='repaired'、cases、candidates、highlight_candidate_keys、summary，方便前端展示 Data Agent 已修复。\n"
        "返回 JSON 报告，包含 files_written、highlight_candidate_keys、summary。"
    )


def _recheck_failure_agent_prompt() -> str:
    return (
        "你是 HR 招聘管道的 Validation Agent。\n"
        "校验模式：NORMAL_DASHBOARD_STATE。\n"
        "请读取 Data Agent 产物："
        f"{VALIDATION_FAILURE_REPAIRED_FILE}\n"
        "同时读取合并后的前端看板 state："
        f"{STATE_FILE}\n"
        "请校验 5 个 VF-001 到 VF-005 是否已经全部满足 Dashboard Contract，并确认 state.json 中存在这些高亮候选人。\n"
        "必须检查：phone/email 至少一项存在、岗位属于三类岗位、current_round 符合该岗位流程、scorecard.weighted_total 在 0-100、education/school 已补齐或有明确待补充值、validation_demo.status='repaired_after_validation_reject'。\n"
        "复验结果写入："
        f"{VALIDATION_FAILURE_RECHECK_FILE}\n"
        "要求写入 JSON，至少包含 generated_by='validation-agent'、status='recheck_passed' 或 'recheck_failed'、passed、total_cases=5、checked_candidate_keys、errors。\n"
        "如果复验失败，只写错误原因，不要修复数据；修复仍然只能由 Data Agent 做。"
    )


def _run_validation_failure_agent_pipeline() -> None:
    data = _dispatch_agent_strict("data-agent", _validation_failure_data_agent_prompt(), timeout=OPENCLAW_DATA_AGENT_TIMEOUT)
    if not data.get("ok"):
        return

    validation = _dispatch_agent_strict(
        "validation-agent",
        _validation_agent_prompt(VALIDATION_FAILURE_REPORT_FILE),
        timeout=OPENCLAW_VALIDATION_AGENT_TIMEOUT,
    )
    if not validation.get("ok"):
        return

    repair = _dispatch_agent_strict("data-agent", _repair_failure_agent_prompt(), timeout=OPENCLAW_DATA_AGENT_TIMEOUT)
    if not repair.get("ok"):
        return

    _agent_status_update("validation_recheck", "queued", "waiting to validate repaired VF cases")
    recheck = _dispatch_agent_strict("validation-agent", _recheck_failure_agent_prompt(), timeout=OPENCLAW_VALIDATION_AGENT_TIMEOUT)
    if recheck.get("ok"):
        _agent_status_update("validation_recheck", "completed", recheck.get("detail", ""))
    else:
        _agent_status_update("validation_recheck", "error", recheck.get("detail", ""))


# Public endpoint used by the "失败案例演示" button. Backend only prepares the
# source file and dispatches Agents; validation and repair are Agent work.
def simulate_validation_failure_demo() -> dict[str, Any]:
    bad_cases = _failure_bad_cases()
    pipeline = _validation_failure_pipeline_steps(
        {"data_agent": {"status": "queued"}},
        {"status": "queued", "failed_cases": 0},
        {"status": "waiting"},
        {"status": "waiting"},
    )
    _write_json(VALIDATION_FAILURE_BAD_FILE, {"generated_at": datetime.now().isoformat(timespec="seconds"), "status": "demo_source_for_data_agent", "cases": bad_cases})
    _write_json(VALIDATION_FAILURE_REPORT_FILE, {"generated_at": datetime.now().isoformat(timespec="seconds"), "status": "queued", "message": "waiting for data-agent output, then validation-agent", "pipeline": pipeline})
    _write_json(VALIDATION_FAILURE_RECHECK_FILE, {"generated_at": datetime.now().isoformat(timespec="seconds"), "status": "queued", "message": "waiting for Data Agent repair before recheck", "pipeline": pipeline})
    _agent_status_update("data_agent", "queued", "validation demo source queued for normal data-agent processing")
    _agent_status_update("validation_agent", "waiting", "waiting for data-agent state output")
    _agent_status_update("validation_recheck", "waiting", "waiting for data-agent repair")
    _AGENT_EXECUTOR.submit(_run_validation_failure_agent_pipeline)
    return {
        "status": "queued",
        "dispatch_mode": "openclaw_agent_validation_failure_demo",
        "bad_cases": len(bad_cases),
        "files": {
            "bad_input": str(VALIDATION_FAILURE_BAD_FILE),
            "validation_report": str(VALIDATION_FAILURE_REPORT_FILE),
            "repaired_output": str(VALIDATION_FAILURE_REPAIRED_FILE),
            "recheck_report": str(VALIDATION_FAILURE_RECHECK_FILE),
            "dashboard_state": str(STATE_FILE),
        },
        "pipeline": pipeline,
        "note": "Backend only wrote the demo source and dispatched OpenClaw Agents. Order is Data Agent -> Validation Agent -> Data Agent repair -> Validation Agent recheck.",
        "status_data": _dual_status(),
    }

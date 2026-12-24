"""6 个工具契约 + 可运行实现（W1）。

设计约束（对应《开发清单》第 5 节）：
- 一个工具只做一件事；返回结构化 dict，错误一律 {"error": "..."}，不抛异常给模型
- 写操作走「确认闸门」：created_work_order 默认只返回待确认单，confirm=True 才落库
- 幂等键 = session_id + tool_call_id，重放不重复建单
- 每次调用写 tool_call_log（留痕 + 成本）
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from . import db, retrieval

# ---------------------------------------------------------------- 工具契约

ASSET_STATUS = ["running", "idle", "fault", "scrapped"]
PRIORITIES = ["low", "normal", "high", "urgent"]

TOOLS: list[dict] = [
    {
        "name": "search_asset",
        "description": "按名称、编号、产线或位置模糊查询设备，返回最多 10 条。用户说「3号线那台空压机」时用这个。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "设备名称或编号片段，如「空压机」「EQ-3-0007」"},
                "line": {"type": "string", "description": "产线，可选，如「3号线」"},
                "status": {"type": "string", "enum": ASSET_STATUS, "description": "设备状态，可选"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "get_asset_detail",
        "description": "查一台设备的档案、最近 5 条维修/保养记录与累计维修成本。需要精确编号。",
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "设备编号，如 EQ-3-0007"}},
            "required": ["code"],
        },
    },
    {
        "name": "list_inspection_tasks",
        "description": "查巡检任务。scope=week 查本周（含逾期），scope=overdue 只查逾期未完成。",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["week", "overdue"], "description": "范围"},
                "line": {"type": "string", "description": "产线，可选"},
            },
            "required": ["scope"],
        },
    },
    {
        "name": "create_work_order",
        "description": "为设备创建维修/保养工单。写操作：先返回待确认单，用户确认后再次调用并传 confirm=true 才落库。",
        "parameters": {
            "type": "object",
            "properties": {
                "asset_code": {"type": "string", "description": "设备编号"},
                "issue": {"type": "string", "description": "问题描述，如「运行中有异响」"},
                "priority": {"type": "string", "enum": PRIORITIES, "description": "优先级"},
                "confirm": {"type": "boolean", "description": "用户是否已确认，默认 false"},
            },
            "required": ["asset_code", "issue", "priority"],
        },
    },
    {
        "name": "query_spare_parts",
        "description": "按名称或编号查备件库存，返回库存量与是否低于安全库存。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "备件名称或编号片段"},
                "only_low": {"type": "boolean", "description": "只看低于安全库存的，默认 false"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "search_knowledge",
        "description": "检索设备手册与历史工单，回答「E-201 报警是什么意思」这类问题。回答必须引用来源。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "问题或关键词，如「E-201」「排气温度高」"},
                "limit": {"type": "integer", "description": "返回条数，默认 3，最大 5"},
            },
            "required": ["query"],
        },
    },
]

# 角色 → 可调用工具（越权拦截的第一道闸）
ROLE_TOOLS = {
    "guest": {"search_asset", "get_asset_detail", "query_spare_parts", "search_knowledge"},
    "operator": {"search_asset", "get_asset_detail", "list_inspection_tasks",
                 "query_spare_parts", "search_knowledge"},
    "dispatcher": {"search_asset", "get_asset_detail", "list_inspection_tasks",
                   "create_work_order", "query_spare_parts", "search_knowledge"},
    "admin": {t["name"] for t in TOOLS},
}

TOOL_MAP: dict[str, Callable[..., dict]] = {}


def tool(fn: Callable[..., dict]) -> Callable[..., dict]:
    TOOL_MAP[fn.__name__] = fn
    return fn


def _rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


# ---------------------------------------------------------------- 实现

@tool
def search_asset(keyword: str, line: str | None = None, status: str | None = None,
                 limit: int = 10) -> dict:
    conn = db.connect()
    sql = ("SELECT code, name, line, location, status FROM asset "
           "WHERE deleted_at IS NULL AND (name LIKE ? OR code LIKE ? OR location LIKE ?)")
    args: list[Any] = [f"%{keyword}%"] * 3
    if line:
        sql += " AND line = ?"
        args.append(line)
    if status:
        sql += " AND status = ?"
        args.append(status)
    sql += " ORDER BY code LIMIT ?"
    args.append(limit)
    rows = _rows(conn.execute(sql, args))
    conn.close()
    if not rows:
        return {"error": "no_match", "hint": f"没有匹配「{keyword}」的设备，可换关键词或去掉产线/状态过滤"}
    return {"count": len(rows), "items": rows}


@tool
def get_asset_detail(code: str) -> dict:
    conn = db.connect()
    a = conn.execute(
        "SELECT a.*, c.name AS category FROM asset a LEFT JOIN asset_category c ON c.id=a.category_id "
        "WHERE a.code = ? AND a.deleted_at IS NULL", (code,)).fetchone()
    if not a:
        conn.close()
        return {"error": "not_found", "hint": f"设备编号「{code}」不存在"}
    recs = _rows(conn.execute(
        "SELECT action, parts_json, cost, finished_at FROM maintenance_record "
        "WHERE asset_id = ? ORDER BY finished_at DESC LIMIT 5", (a["id"],)))
    total = conn.execute("SELECT COALESCE(SUM(cost),0) s, COUNT(*) c FROM maintenance_record WHERE asset_id=?",
                         (a["id"],)).fetchone()
    conn.close()
    for r in recs:
        r["parts"] = json.loads(r.pop("parts_json") or "[]")
    return {"asset": dict(a), "recent_records": recs,
            "lifetime": {"records": total["c"], "cost": round(total["s"], 2)}}


@tool
def list_inspection_tasks(scope: str = "week", line: str | None = None,
                          today: str = "2026-12-01", limit: int = 20) -> dict:
    conn = db.connect()
    if scope == "overdue":
        sql = ("SELECT t.due_date, t.status, t.assignee, a.code, a.name, a.line FROM inspection_task t "
               "JOIN asset a ON a.id=t.asset_id WHERE t.status IN ('pending','missed','running') AND t.due_date < ?")
        args: list[Any] = [today]
    else:
        sql = ("SELECT t.due_date, t.status, t.assignee, a.code, a.name, a.line FROM inspection_task t "
               "JOIN asset a ON a.id=t.asset_id WHERE t.due_date BETWEEN date(?, '-7 day') AND date(?, '+6 day')")
        args = [today, today]
    if line:
        sql += " AND a.line = ?"
        args.append(line)
    sql += " ORDER BY t.due_date LIMIT ?"
    args.append(limit)
    rows = _rows(conn.execute(sql, args))
    stat = conn.execute(
        "SELECT status, COUNT(*) c FROM inspection_task GROUP BY status").fetchall()
    conn.close()
    return {"scope": scope, "count": len(rows), "items": rows,
            "all_status": {r["status"]: r["c"] for r in stat}}


@tool
def create_work_order(asset_code: str, issue: str, priority: str = "normal",
                      confirm: bool = False, session_id: str = "sess-demo",
                      call_id: str = "c0", actor: str = "u-001") -> dict:
    if not (issue or "").strip():
        return {"error": "invalid_args", "hint": "issue 不能为空：要写清楚设备出了什么问题"}
    if len(issue) > 200:
        return {"error": "invalid_args", "hint": "issue 超过 200 字，请精简"}
    conn = db.connect()
    a = conn.execute("SELECT id, code, name FROM asset WHERE code=? AND deleted_at IS NULL",
                     (asset_code,)).fetchone()
    if not a:
        conn.close()
        return {"error": "not_found", "hint": f"设备编号「{asset_code}」不存在，先调 search_asset 确认"}
    if priority not in PRIORITIES:
        conn.close()
        return {"error": "bad_priority", "hint": f"priority 只能是 {PRIORITIES}"}
    if not confirm:
        conn.close()
        return {"status": "pending_confirmation", "preview": {
            "asset": f"{a['code']} · {a['name']}", "issue": issue, "priority": priority},
            "next": "请向用户复述这张工单并等待确认，确认后再调用本工具并传 confirm=true"}

    key = f"{session_id}:{call_id}"
    hit = conn.execute("SELECT no, created_at FROM work_order WHERE idempotency_key=?", (key,)).fetchone()
    if hit:  # 幂等重放
        conn.close()
        return {"status": "duplicated", "no": hit["no"], "note": "同一幂等键已建过单，返回原工单"}
    seq = conn.execute("SELECT COUNT(*) c FROM work_order WHERE no LIKE 'WO-2026-%'").fetchone()["c"] + 1
    no = f"WO-2026-{90000 + seq:05d}"
    conn.execute(
        "INSERT INTO work_order(no,asset_id,type,priority,status,description,created_by,created_at,idempotency_key) "
        "VALUES (?,?,'repair',?,'open',?,?,datetime('now'),?)",
        (no, a["id"], priority, issue, actor, key))
    conn.commit()
    row = dict(conn.execute("SELECT no, status, priority, created_at FROM work_order WHERE no=?", (no,)).fetchone())
    conn.close()
    return {"result": "created", **row}


@tool
def query_spare_parts(keyword: str, only_low: bool = False, limit: int = 10) -> dict:
    conn = db.connect()
    sql = "SELECT code, name, spec, stock, safety_stock, unit FROM spare_part WHERE name LIKE ? OR code LIKE ?"
    args: list[Any] = [f"%{keyword}%"] * 2
    if only_low:
        sql += " AND stock < safety_stock"
    sql += " ORDER BY (stock < safety_stock) DESC, code LIMIT ?"
    args.append(limit)
    rows = _rows(conn.execute(sql, args))
    conn.close()
    for r in rows:
        r["low_stock"] = r["stock"] < r["safety_stock"]
    if not rows:
        return {"error": "no_match", "hint": f"没有匹配「{keyword}」的备件"}
    return {"count": len(rows), "items": rows}


_TOKEN_RE = re.compile(r"[A-Za-z]{1,4}-\d{2,4}|\d{2,4}|[A-Za-z]{2,}|[\u4e00-\u9fa5]{2,}")


def _tokens(q: str) -> list[str]:
    """把「E-201 报警」拆成 ['E-201','报警']；中文长词再切 2 字滑窗，避免整句匹配不到。

    教训：用整串 LIKE '%E-201 报警%' 会一条都命中不了——手册里是「E-201 排气温度过高」，
    中间隔了字。必须按词打分，不能整串匹配。
    """
    out: list[str] = []
    for m in _TOKEN_RE.findall(q):
        if m not in out:
            out.append(m)
        if re.fullmatch(r"[\u4e00-\u9fa5]{4,}", m):
            for i in range(len(m) - 1):
                bg = m[i:i + 2]
                if bg not in out:
                    out.append(bg)
    return out


@tool
def search_knowledge(query: str, limit: int = 3) -> dict:
    """混合检索手册（BM25 + 字符 2-gram 余弦 + 稀有词覆盖，见 retrieval.py）。

    与 W1 的区别：W1 是「按词出现次数排序」，同一本手册的 v1/v2/v3 会把 top_k 塞满
    同一句的拷贝；W3 走统一索引（去重 + 归一化打分 + 置信度阈值），低分直接判无证据。
    """
    limit = max(1, min(int(limit), 5))
    res = retrieval.search(query, top_k=limit)
    sources = [{"type": "manual", "title": h["title"], "chunk": h["chunk_no"],
                "text": h["content"][:160], "score": h["score"]}
               for h in res["hits"]]

    terms = _tokens(query)
    orders = []
    if terms:
        conn = db.connect()
        rows = _rows(conn.execute(
            "SELECT w.no, w.description, a.code FROM work_order w JOIN asset a ON a.id=w.asset_id "
            "ORDER BY w.created_at DESC LIMIT 500"))
        conn.close()

        def score(text: str) -> int:
            return sum(1 for t in terms if t.lower() in text.lower())

        orders = sorted(((score(r["description"]), r) for r in rows), key=lambda x: -x[0])
        orders = [r for s, r in orders if s > 0][:limit]

    if not res["confident"] and not orders:
        return {"error": "no_evidence",
                "best_score": res["best_score"],
                "hint": "手册与历史工单里都没有这条，按规则应回答「手册里没有，建议联系厂家」，不要编造"}
    sources += [{"type": "work_order", "no": o["no"], "text": f"{o['code']} · {o['description']}"}
                for o in orders]
    return {"count": len(sources), "sources": sources, "citation_required": True,
            "retrieval": {"best_score": res["best_score"], "confident": res["confident"]}}


# ---------------------------------------------------------------- 调度层（双重校验 + 留痕）

def call(name: str, args: dict, role: str = "dispatcher", session_id: str = "sess-demo",
         call_id: str = "c0") -> dict:
    """唯一的工具入口：先查角色白名单，再执行，最后写 tool_call_log。"""
    if name not in ROLE_TOOLS.get(role, set()):
        out = {"error": "forbidden", "hint": f"角色 {role} 无权调用 {name}"}
        _log(session_id, name, args, "forbidden", 0)
        return out
    fn = TOOL_MAP.get(name)
    if not fn:
        return {"error": "unknown_tool"}
    t0 = time.perf_counter()
    try:
        out = fn(**args, session_id=session_id, call_id=call_id) if name == "create_work_order" else fn(**args)
        code = "ok" if not out.get("error") else out["error"]
    except TypeError as e:      # 参数不符合契约
        out, code = {"error": "bad_arguments", "detail": str(e)}, "bad_arguments"
    except Exception as e:      # 兜底，不让异常冒到模型
        out, code = {"error": "internal", "detail": str(e)}, "internal"
    _log(session_id, name, args, code, int((time.perf_counter() - t0) * 1000))
    return out


def _log(session_id: str, name: str, args: dict, code: str, latency: int) -> None:
    conn = db.connect()
    conn.execute(
        "INSERT INTO tool_call_log(session_id,tool,args_json,result_code,latency_ms) VALUES (?,?,?,?,?)",
        (session_id, name, json.dumps(args, ensure_ascii=False), code, latency))
    conn.commit()
    conn.close()

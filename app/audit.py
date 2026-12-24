"""W4 成本与审计闸。

三道闸，全部落在数据库里、可事后查：
1. **预算闸**：每次会话有 token 预算（`chat_session.token_budget`，默认 8000），
   每轮模型调用前先看剩余额度；不够就拒跑，而不是「先花完再说」。
2. **记账**：每次模型调用写 `llm_call_log`（token、金额、耗时、是否失败），
   金额按 DeepSeek 公开价（输入 2 元/百万、输出 8 元/百万）折算。
3. **审计链**：`audit_log` 每条记录带 `hash_prev`/`hash_self`，改动任一条都会断链，
   `verify_chain()` 可一次性验完。

为什么不做「超预算自动降级」：降级意味着模型在不知道被削的情况下继续答，
会产出半截答案还不报错。宁可停，也不要静默降质。
"""
from __future__ import annotations

import hashlib
import json
import time

from . import db

DEFAULT_BUDGET = 8000          # tokens / 会话
PRICE_IN = 2.0 / 1_000_000     # 元 / token
PRICE_OUT = 8.0 / 1_000_000


class BudgetExceeded(RuntimeError):
    """本会话已用完 token 预算。"""


def ensure_session(session_id: str, *, role: str = "operator", budget: int = DEFAULT_BUDGET) -> None:
    conn = db.connect()
    conn.execute(
        "INSERT OR IGNORE INTO chat_session (id, user_id, role, token_budget) VALUES (?,?,?,?)",
        (session_id, "demo-user", role, budget))
    conn.execute("UPDATE chat_session SET last_active = CURRENT_TIMESTAMP WHERE id = ?", (session_id,))
    conn.commit()
    conn.close()


def used_tokens(session_id: str) -> int:
    conn = db.connect()
    row = conn.execute(
        "SELECT COALESCE(SUM(tokens_in + tokens_out), 0) t FROM llm_call_log WHERE session_id = ?",
        (session_id,)).fetchone()
    conn.close()
    return int(row["t"])


def remaining(session_id: str) -> int:
    conn = db.connect()
    row = conn.execute("SELECT token_budget FROM chat_session WHERE id = ?", (session_id,)).fetchone()
    conn.close()
    budget = int(row["token_budget"]) if row else DEFAULT_BUDGET
    return max(0, budget - used_tokens(session_id))


def check(session_id: str, est_tokens: int = 1200) -> None:
    """调模型之前过一道：剩余额度连一次典型请求都撑不住就抛异常。"""
    if remaining(session_id) < est_tokens:
        raise BudgetExceeded(f"会话 {session_id} 剩余 {remaining(session_id)} tokens，不足一次调用")


def record_call(session_id: str, *, model: str, usage: dict, latency_ms: int,
                ok: bool = True, note: str = "") -> float:
    tin = int(usage.get("prompt_tokens") or 0)
    tout = int(usage.get("completion_tokens") or 0)
    cost = tin * PRICE_IN + tout * PRICE_OUT
    conn = db.connect()
    conn.execute(
        "INSERT INTO llm_call_log (session_id, model, tokens_in, tokens_out, cost, latency_ms, ok, note) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (session_id, model, tin, tout, round(cost, 6), int(latency_ms), 1 if ok else 0, note))
    conn.commit()
    conn.close()
    return cost


def report(session_id: str | None = None) -> dict:
    conn = db.connect()
    where, args = ("WHERE session_id = ?", (session_id,)) if session_id else ("", ())
    rows = conn.execute(
        f"SELECT session_id, COUNT(*) calls, SUM(tokens_in) tin, SUM(tokens_out) tout, "
        f"SUM(cost) cost, SUM(latency_ms) ms FROM llm_call_log {where} GROUP BY session_id",
        args).fetchall()
    conn.close()
    items = [{"session_id": r["session_id"], "calls": r["calls"], "tokens_in": r["tin"],
              "tokens_out": r["tout"], "cost_cny": round(r["cost"] or 0, 4),
              "latency_s": round((r["ms"] or 0) / 1000, 1)} for r in rows]
    total = round(sum(i["cost_cny"] for i in items), 4)
    return {"sessions": items, "total_cost_cny": total}


# ------------------------------------------------------------------ 审计链

def append_audit(actor: str, action: str, target: str = "", before=None, after=None) -> str:
    conn = db.connect()
    prev = conn.execute("SELECT hash_self FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    hash_prev = prev["hash_self"] if prev else "genesis"
    payload = json.dumps({"actor": actor, "action": action, "target": target,
                          "before": before, "after": after, "prev": hash_prev},
                         ensure_ascii=False, sort_keys=True)
    hash_self = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT INTO audit_log (actor, action, target, before_json, after_json, hash_prev, hash_self) "
        "VALUES (?,?,?,?,?,?,?)",
        (actor, action, target,
         json.dumps(before, ensure_ascii=False) if before is not None else None,
         json.dumps(after, ensure_ascii=False) if after is not None else None,
         hash_prev, hash_self))
    conn.commit()
    conn.close()
    return hash_self


def verify_chain() -> tuple[bool, int, str]:
    """逐条重算哈希；任何一条被改动（`hash_self` 与内容不符，或 `hash_prev` 接不上）都会被抓出来。"""
    conn = db.connect()
    rows = conn.execute("SELECT id, actor, action, target, before_json, after_json, "
                        "hash_prev, hash_self FROM audit_log ORDER BY id").fetchall()
    conn.close()
    prev = "genesis"
    for r in rows:
        if r["hash_prev"] != prev:
            return False, r["id"], "hash_prev 与上一条的 hash_self 不一致"
        payload = json.dumps({"actor": r["actor"], "action": r["action"], "target": r["target"],
                              "before": json.loads(r["before_json"]) if r["before_json"] else None,
                              "after": json.loads(r["after_json"]) if r["after_json"] else None,
                              "prev": r["hash_prev"]},
                             ensure_ascii=False, sort_keys=True)
        if hashlib.sha256(payload.encode("utf-8")).hexdigest() != r["hash_self"]:
            return False, r["id"], "内容被改动，哈希不匹配"
        prev = r["hash_self"]
    return True, len(rows), "链完整"


if __name__ == "__main__":  # python -m app.audit
    print(json.dumps(report(), ensure_ascii=False, indent=2))
    ok, n, msg = verify_chain()
    print(f"审计链：{'✅' if ok else '❌'} {n} 条 · {msg}")

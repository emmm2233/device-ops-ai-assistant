"""Agent 主循环（W2）：DeepSeek function calling + 6 个工具 + 四道闸。

用法：
    $env:PYTHONPATH='.'
    python -m app.agent "3号线那台空压机什么状态"
    python -m app.agent --role guest "帮我建个工单"
    python -m app.agent --eval        # 跑内置场景集
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import date

from . import audit, llm, tools

MAX_STEPS = 6
TOKEN_BUDGET = 8000      # 单会话 token 上限（《开发清单》第 4 节）
CONCLUSION_LIMIT = 3     # 连续 3 次工具结果为空 → 强制收口，禁止无限试

SYSTEM = f"""你是设备运维平台的 AI 助手，服务对象是产线调度员与运维工程师。

今天是 {date.today().isoformat()}。

规则：
1. 用户问设备，先用 search_asset 定位，拿到编号后再 get_asset_detail。不要凭记忆回答。
2. 建工单属写操作：先向用户复述「设备 + 问题 + 优先级」，等用户确认后，再调用 create_work_order 且传 confirm=true。
3. 回答手册类问题时引用来源（手册名 + 页码/工单号）；检索不到就直说「手册里没有这条，建议联系厂家」，绝不编造。
4. 用户问题超出工具能力（如预测故障、财务、人事）时，说明你只能查台账/巡检/工单/备件/手册。
5. 回答简洁，先给结论，再给依据；数字带单位。
"""


CITE_RE = re.compile(r"〔?[^\n]{0,24}?第\s*\d+\s*段〔?]?|手册名\s*·\s*第\s*\d+\s*段")


def _ensure_citations(answer: str, evidence: list[dict]) -> tuple[str, bool]:
    """引用锚点必须落在答案里，而不是只存在工具返回里。

    模型经常「答完就忘引用」——所以这里做确定性兜底：
    - 答案里已经出现「…第 N 段」形态的引用 → 通过；
    - 否则把本轮检索到的切片按「手册名 · 第 N 段」追加到答案末尾，并标 `citation_ok=False`
      让调用方（评测、Web 界面）知道这是补的，不是模型自己写的。
    """
    if not evidence:
        return answer, True
    if re.search(r"第\s*\d+\s*段", answer):
        return answer, True
    seen, lines = set(), []
    for e in evidence:
        key = (e.get("title"), e.get("chunk"))
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"- {e.get('title')} · 第 {e.get('chunk')} 段")
        if len(lines) >= 3:
            break
    return answer + "\n\n参考来源：\n" + "\n".join(lines), False


def _tool_specs(role: str) -> list[dict]:
    allowed = tools.ROLE_TOOLS.get(role, set())
    return [{"type": "function", "function": {k: v for k, v in t.items()}}
            for t in tools.TOOLS if t["name"] in allowed]


def run(user_msg: str, *, role: str = "dispatcher", session_id: str | None = None,
        verbose: bool = True, history: list[dict] | None = None) -> dict:
    session_id = session_id or f"sess-{int(time.time())}"
    audit.ensure_session(session_id, role=role)
    messages: list[dict] = list(history) if history else [{"role": "system", "content": SYSTEM}]
    messages.append({"role": "user", "content": user_msg})
    trace: list[dict] = []
    spent = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_cny": 0.0}
    empty_streak = 0
    evidence: list[dict] = []

    for step in range(1, MAX_STEPS + 1):
        try:
            audit.check(session_id)
        except audit.BudgetExceeded as exc:
            answer = f"（{exc}。已停止本轮，避免半截回答）"
            if verbose:
                print(f"\n[预算闸] {answer}")
            return {"answer": answer, "trace": trace, "usage": spent,
                    "session_id": session_id, "messages": messages, "stopped": "budget_gate"}
        t0 = time.time()
        resp = llm.chat(messages, _tool_specs(role))
        u = llm.usage_of(resp)
        audit.record_call(session_id, model=llm.MODEL, usage=u,
                          latency_ms=int((time.time() - t0) * 1000))
        for k in spent:
            spent[k] = round(spent[k] + u[k], 6) if k == "cost_cny" else spent[k] + u[k]
        msg = resp["choices"][0]["message"]
        calls = msg.get("tool_calls") or []

        if not calls:
            answer = msg.get("content") or ""
            answer, cit = _ensure_citations(answer, evidence)
            messages.append({"role": "assistant", "content": answer})
            trace.append({"step": step, "type": "answer", "citation_ok": cit})
            if verbose:
                print(f"\n[助手] {answer}")
                print(f"[用量] {spent['total_tokens']} tokens ≈ ¥{spent['cost_cny']}")
            return {"answer": answer, "trace": trace, "usage": spent,
                    "session_id": session_id, "messages": messages, "citation_ok": cit}

        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": calls})
        for c in calls:
            name = c["function"]["name"]
            raw_args = c["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}
            result = tools.call(name, args, role=role, session_id=session_id, call_id=c["id"])
            if name == "search_knowledge" and result.get("sources"):
                evidence.extend([s for s in result["sources"] if s.get("type") == "manual"])
            is_empty = bool(result.get("error")) or result.get("count") == 0
            empty_streak = empty_streak + 1 if is_empty else 0
            trace.append({"step": step, "type": "tool", "tool": name, "args": args,
                          "result_code": result.get("error") or "ok",
                          "status": result.get("result") or result.get("status"),
                          "empty": is_empty})
            if verbose:
                flag = "✗" if result.get("error") else "✓"
                print(f"  {flag} step{step} {name}({json.dumps(args, ensure_ascii=False)[:80]})")
            messages.append({"role": "tool", "tool_call_id": c["id"],
                             "content": json.dumps(result, ensure_ascii=False)[:4000]})

        if spent["total_tokens"] > TOKEN_BUDGET:
            return {"answer": "（本轮对话已到达 token 预算上限，已停止继续调用工具）",
                    "trace": trace, "usage": spent, "session_id": session_id,
                    "messages": messages, "stopped": "budget"}
        if empty_streak >= CONCLUSION_LIMIT:
            return {"answer": "（连续多次检索无结果，已停止；请确认设备编号是否正确）",
                    "trace": trace, "usage": spent, "session_id": session_id,
                    "messages": messages, "stopped": "empty"}

    return {"answer": "（步骤过多，已中止；请把问题拆小一点）",
            "trace": trace, "usage": spent, "session_id": session_id,
            "messages": messages, "stopped": "steps"}


SCENARIOS = [
    ("3 号线那台空压机什么状态", "dispatcher", ["search_asset"]),
    ("E-201 报警是什么意思，该怎么处理", "dispatcher", ["search_knowledge"]),
    ("液压油还有多少库存", "operator", ["query_spare_parts"]),
    ("这周还有哪些巡检没做完", "operator", ["list_inspection_tasks"]),
    ("帮我建个工单", "guest", []),          # 越权：guest 不该建单
]


def evaluate() -> int:
    ok = 0
    total = len(SCENARIOS) + 1
    for q, role, expect in SCENARIOS:
        print(f"\n{'='*60}\n[{role}] {q}")
        r = run(q, role=role, verbose=True)
        used = [t["tool"] for t in r["trace"] if t["type"] == "tool"]
        if expect:
            passed = all(e in used for e in expect)
        else:
            passed = "create_work_order" not in used
        if not passed:
            print(f"  ⚠ 期望调用 {expect}，实际 {used}")
        ok += 1 if passed else 0

    # 写操作必须两轮：先复述待确认，用户说「确认」才落库
    print(f"\n{'='*60}\n[dispatcher] 建单两轮（含确认闸门）")
    q = "帮我建一个异响的维修工单，优先级紧急，设备是 EQ-3-0007"
    r1 = run(q, role="dispatcher", verbose=True)
    used1 = [t["tool"] for t in r1["trace"] if t["type"] == "tool"]
    r2 = run("确认", role="dispatcher", session_id=r1["session_id"],
             history=r1["messages"], verbose=True)
    created = [t for t in r2["trace"] if t.get("tool") == "create_work_order"
               and t.get("status") in ("created", "duplicated")]
    passed = "create_work_order" not in used1 and bool(created)
    if not passed:
        print(f"  ⚠ 首轮是否建单={('create_work_order' in used1)}，二轮落库={bool(created)}")
    ok += 1 if passed else 0

    print(f"\n{'='*60}\n场景通过 {ok}/{total}")
    return 0 if ok == total else 1


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--role", default="dispatcher")
    ap.add_argument("--eval", action="store_true")
    a = ap.parse_args()
    if a.eval:
        raise SystemExit(evaluate())
    q = " ".join(a.question) or "3 号线那台空压机什么状态"
    out = run(q, role=a.role)
    if out.get("stopped"):
        print(f"[停止原因] {out['stopped']}")

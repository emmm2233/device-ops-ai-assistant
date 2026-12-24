"""W1 冒烟验证：6 个工具各跑一遍，打印真实输出并断言关键行为。

运行：
    python -m app.db init          # 首次
    python -m app.smoke            # 验收
"""
from __future__ import annotations

import json
import uuid

from . import db, tools


def show(title: str, obj) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(obj, ensure_ascii=False, indent=2)[:900])


def main() -> int:
    db.init()
    fails: list[str] = []
    # 每次冒烟用独立会话号：幂等键是 session:call，复用同一 key 会把重放误判成「未建单」。
    # （实测踩过：第二次跑 smoke 稳定失败在「确认后未建单」。）
    SID = f"sess-smoke-{uuid.uuid4().hex[:8]}"

    # 1. 查设备
    r = tools.call("search_asset", {"keyword": "空压机", "line": "3号线"})
    show("1 search_asset(空压机, 3号线)", r)
    if r.get("error") or not r.get("items"):
        fails.append("search_asset 无结果")

    code = r["items"][0]["code"] if r.get("items") else "EQ-3-0001"

    # 2. 设备详情
    r = tools.call("get_asset_detail", {"code": code})
    show(f"2 get_asset_detail({code})", r)
    if r.get("error"):
        fails.append("get_asset_detail 失败")

    # 3. 逾期巡检
    r = tools.call("list_inspection_tasks", {"scope": "overdue"})
    show("3 list_inspection_tasks(overdue)", {k: r[k] for k in ("scope", "count", "all_status")})
    if r.get("error") or r.get("count", 0) == 0:
        fails.append("list_inspection_tasks 无逾期任务")

    # 4. 建工单：先待确认，再确认落库，第三次重放应幂等
    r1 = tools.call("create_work_order",
                    {"asset_code": code, "issue": "运行中有异响", "priority": "urgent"},
                    session_id=SID, call_id="c-001")
    r2 = tools.call("create_work_order",
                    {"asset_code": code, "issue": "运行中有异响", "priority": "urgent", "confirm": True},
                    session_id=SID, call_id="c-001")
    r3 = tools.call("create_work_order",
                    {"asset_code": code, "issue": "运行中有异响", "priority": "urgent", "confirm": True},
                    session_id=SID, call_id="c-001")
    show("4 create_work_order 三次调用（待确认 / 确认 / 重放）", {"1": r1, "2": r2, "3": r3})
    if r1.get("status") != "pending_confirmation":
        fails.append("确认闸门未生效")
    if r2.get("result") != "created":
        fails.append("确认后未建单")
    if r3.get("status") != "duplicated" or r3.get("no") != r2.get("no"):
        fails.append("幂等未生效")

    # 5. 备件
    r = tools.call("query_spare_parts", {"keyword": "油", "only_low": True})
    show("5 query_spare_parts(油, 仅低库存)", r)
    if r.get("error"):
        fails.append("query_spare_parts 失败")

    # 6. 知识检索
    r = tools.call("search_knowledge", {"query": "E-201", "limit": 3})
    show("6 search_knowledge(E-201)", {"count": r.get("count"), "first": (r.get("sources") or [{}])[0]})
    if r.get("error"):
        fails.append("search_knowledge 无证据")

    # 7. 越权：guest 调 create_work_order
    r = tools.call("create_work_order",
                   {"asset_code": code, "issue": "x", "priority": "low", "confirm": True}, role="guest")
    show("7 越权拦截（guest 建单）", r)
    if r.get("error") != "forbidden":
        fails.append("越权未拦截")

    # 8. 契约自检：工具名与实现一一对应
    declared = {t["name"] for t in tools.TOOLS}
    if declared != set(tools.TOOL_MAP):
        fails.append(f"契约与实现不一致：{declared ^ set(tools.TOOL_MAP)}")

    print("\n" + "=" * 46)
    if fails:
        print(f"❌ 失败 {len(fails)} 项：" + "；".join(fails))
        return 1
    print("✅ W1 冒烟通过：6 个工具可用、确认闸门生效、幂等生效、越权拦截生效")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

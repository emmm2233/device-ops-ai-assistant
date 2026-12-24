# 设备运维 AI 助手 · 发布合规链执行报告

> 2026-12-24 · 执行：dsh-lead · 项目：20261201-device-ops-ai-assistant
> 仓库：**https://github.com/emmm2233/device-ops-ai-assistant**（public）

## 结论

合规链全部步骤执行完毕：5 个文件消毒/校正、复核通过（smoke ✅、eval50 全量 **54/54**）、仓库已公开推送。

## 执行明细

| 步骤 | 结果 |
|---|---|
| 冒烟复跑 | ✅ `python -m app.smoke` 通过（6 工具 / 确认闸 / 幂等 / 越权拦截） |
| 全量评测复跑 | ✅ `python -m app.eval50` **54/54**（52 离线 + 2 真调用；`data/eval50-report.json` total=54 / rate=1.0，2026-12-24） |
| 离线评测复跑 | ✅ 52/52（零成本，可进 CI） |
| 密钥扫描 | ✅ 仓库内无 key 素材（无 `sk-` 串、无 key 文件）；`.dockerignore` 挡 `*.env` / `*key*.txt` |
| key 读取路径消毒 | ✅ `app/llm.py` 改 env-only（`DEEPSEEK_API_KEY` / `DEEPSEEK_KEY_FILE`），删硬编码绝对路径与工作区路径引用；消毒后全量复跑通过 |
| manifest 消毒 | ✅ `manifest.json` inputs / external_effects 内部路径改占位符 |
| README 消毒 | ✅ 删内部立项文档路径引用；评测表校正（预算+审计 4→3、补引用纪律 3 行） |
| 断言计数统一 | ✅ 代码重算口径：**54 = 52 离线 + 2 真调用**（检索 20 + 拒答 8 + 权限 7 + 写闸 8 + 注入 3 + 闸门 3 + 引用 3 + 端到端 2）；README / eval50 docstring / build log 全部校正（旧口径 51、49+2、48+3+2 均与代码不符） |
| 诚实边界前置 | ✅ README 顶部新增「诚实边界（先读这个）」节；删陈旧「已知限制（W1–W2 阶段）」节 |
| .gitignore 审计 | ✅ `data/*.db`、`__pycache__/`、`*.pyc` 已覆盖；`data/ops.db` 与 `__pycache__` 确认不入库 |
| run-demo.ps1 BOM | ✅ 已带 BOM（239,187,191），无需修 |
| git init + push | ✅ 初始提交推送公开仓库（main 分支） |

## 改动文件（5）

- `app/llm.py` — key 读取 env-only 化
- `app/eval50.py` — docstring/注释计数校正（54=52+2；权限类 7、注入类 3）
- `README.md` — 内部路径删除、计数统一、诚实边界前置、评测表校正
- `log/w3-w6-build-log-v1-20261201.md` — 计数校正 + 追加「校正（2026-12-24）」注记
- `manifest.json` — inputs/external_effects 消毒 + 产物哈希更新 + 本报告登记

## 对外声称口径（统一版 · README / 打招呼语 / 面试三处一致）

- 「54 条断言（52 离线 + 2 真调用）全过；离线是系统闸断言（检索/权限/写闸/注入/预算/审计/引用/拒答），不是对话 NLU 评测。」
- 「检索是词面混合（BM25 + 字符 2-gram + 稀有词覆盖，权重由网格搜索定），不是向量检索；embedding 分量是接真实语料后的下一步。」
- 「语料是合成样例；单机演示（SQLite），生产应接 MySQL；Dockerfile 已写但未在本机 build 验证。」

## 3 分钟演示视频脚本（供录制）

| 时间 | 内容 |
|---|---|
| 0:00–0:20 | 问题设定：给设备运维平台加对话式助手；目标 =「AI 敢动生产」：能审计、能回滚、越权拦得住、调用有成本上限 |
| 0:20–0:50 | 造数与冒烟：`python -m app.db init`（2,000 台账 / 30,000 工单 / 150 手册切片）→ `python -m app.smoke` 四道闸全绿 |
| 0:50–1:50 | 三场景实演（`python -m app.web`，http://127.0.0.1:8765）：① 「3 号线那台空压机什么状态」→ `search_asset` 指出唯一故障机；② 「E-201 报警怎么处理」→ `search_knowledge` 返回手册证据 + 段落号引用；③ guest 要求建单 → `forbidden` 拦截；dispatcher 建单 → 首轮复述待确认、次轮落库、重放返回 `duplicated` |
| 1:50–2:30 | 工程内核：工具契约 JSON Schema / 角色白名单 / 幂等键 / 预算闸 8000 / 哈希审计链（篡改可发现）/ eval 54 条断言 |
| 2:30–3:00 | 诚实边界收尾：词面检索非向量 / 合成语料 / 单机演示非生产；下一步 = 真实语料 + embedding + 接 MySQL |

## 遗留事项（非本链）

1. 按上述脚本录制 3 分钟视频并发布（链接可进简历 / 打招呼语）。
2. （可选增强）真实语料 + embedding 分量 + Docker build 验证 + 接 MySQL。
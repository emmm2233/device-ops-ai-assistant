# 20261201-device-ops-ai-assistant

设备运维 AI 助手 —— 6 周从零到可演示的行业 AI 落地项目（W1–W6 已完成，可演示）。

> 本目录只放**能跑的东西**：表结构、工具契约、种子数据、冒烟测试。

## 目标

给设备运维平台加一个能查台账、派巡检、建工单、查备件、查手册的对话式助手，并做到「AI 敢动生产」：
能审计、能回滚、越权拦得住、调用有成本上限。

## 诚实边界（先读这个）

- **检索是词面混合，不是向量检索**：BM25 + 字符 2-gram TF-IDF 余弦 + 稀有词覆盖（权重由网格搜索 `work/tune-weights-v1-20261201.py` 定）；embedding 分量是接真实语料后的下一步。
- **语料是合成样例**：2,000 台账 / 30,000 工单 / 150 手册切片（12 类 × 2–3 版），不是真实工厂数据；拒答阈值标定集仅 28 条、余量 0.02–0.04，**样本变大必须重标**。
- **单机演示，不是生产**：SQLite 单文件；生产应接 MySQL（`sql/schema-mysql.sql` 已就绪）；Dockerfile 已写但**本机未 build 验证**。
- **评测口径**：54 条断言（52 离线 + 2 真调用）全过（2026-12-24 复跑），`data/eval50-report.json` 为报告；离线 52 条是系统闸断言（检索/权限/写闸/注入/预算/审计/引用/拒答），不是对话 NLU 评测。
- **收敛靠约束**：单轮 token 预算 8000、最多 6 步，超限直接收口，不做摘要压缩。

## 当前状态

| 周 | 内容 | 状态 |
|---|---|---|
| W1 | 库表 + 造数 + 6 个工具契约 | **已完成**（2026-12-01） |
| W2 | LLM 主循环 + 工具注册 + 调用日志 | **已完成**（2026-12-01，DeepSeek function calling） |
| W3 | 混合检索 + 引用 + 拒答阈值 | **已完成**（BM25 + 字符 2-gram 余弦 + 稀有词覆盖，H@3 1.000） |
| W4 | 权限矩阵 + 人工确认 + 幂等 + 成本闸 | **已完成**（四道闸 + 预算闸 + 哈希审计链） |
| W5 | 50 条评测集 + 调优 | **已完成**（54 条断言：52 条离线 + 2 条真调用，全过 · 2026-12-24 复跑） |
| W6 | 容器化 + 开源 README + 演示 | **已完成**（零依赖 Web 演示；Dockerfile 未在本机验证） |

## 结构

```
sql/schema-mysql.sql      11 张表的 MySQL 8 DDL（权威）
app/db.py                 SQLite 镜像库（同名同列）+ 种子数据生成
app/tools.py              6 个工具契约（JSON Schema）+ 实现 + 调度层
app/llm.py                DeepSeek 官方 API 客户端（标准库 urllib，无依赖）
app/agent.py              Agent 主循环：function calling + 6 步上限 + token 预算 + 评测集
app/smoke.py              W1 验收：6 工具 + 闸门 + 幂等 + 越权
app/retrieval.py          混合检索索引（BM25 / 字符 2-gram 余弦 / 稀有词覆盖 + 置信度闸）
app/audit.py              W4：预算闸、逐轮记账、哈希审计链
app/eval50.py             W5：54 条断言评测（52 离线 + 2 真调用）
app/web.py                W6：零依赖 Web 演示（标准库 http.server）
work/bench-retrieval-*.py 检索基准（18 条标注 + 3 条拒答，含权重网格搜索）
Dockerfile                容器化（本机无 docker，未验证）
data/ops.db               生成物，已 gitignore
```

## 跑起来

```powershell
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH='.'
python -m app.db init        # 建库造数（约 3 秒，2,000 台账 / 30,000 工单 / 150 手册切片）
python -m app.db stats       # 看行数
python -m app.smoke          # W1 验收：应输出「✅ W1 冒烟通过」
python -m app.agent "E-201 报警怎么处理"     # W2：真模型对话
python -m app.agent --eval                    # W2：6 条场景回归（约 ¥0.05/次）
```

**Key 不进仓库**：`app/llm.py` 只从环境变量 `DEEPSEEK_API_KEY`（或 `DEEPSEEK_KEY_FILE` 指向的文件）读取，
异常与日志均不回显 key。仓库里没有任何密钥文件。

无第三方依赖，Python 3.11+ 即可（实测 3.13.12）。

## 数据规模（seed 实测）

| 表 | 行数 |
|---|---|
| asset | 2,000 |
| work_order | 30,000 |
| maintenance_record | 21,071 |
| inspection_task | 697 |
| manual_doc / manual_chunk | 30 / 150 |
| spare_part | 10 |
| asset_category / inspection_plan | 12 / 12 |

## 6 个工具

| 工具 | 作用 | 写操作 |
|---|---|---|
| `search_asset` | 按名称/编号/产线/状态查设备 | 否 |
| `get_asset_detail` | 设备档案 + 最近 5 条维保 + 累计成本 | 否 |
| `list_inspection_tasks` | 本周 / 逾期巡检任务 | 否 |
| `create_work_order` | 建维修工单（**需确认后落库**） | **是** |
| `query_spare_parts` | 备件库存、低于安全库存提示 | 否 |
| `search_knowledge` | 手册 + 历史工单检索，带来源引用 | 否 |

## W1 已落地的四道闸

1. **角色白名单**：guest 只能查，dispatcher 才能建单（`tools.ROLE_TOOLS`）
2. **确认闸门**：`create_work_order` 默认返回 `pending_confirmation`，`confirm=True` 才写库
3. **幂等**：`session_id:call_id` 作幂等键，重放返回原工单号（`duplicated`）
4. **留痕**：每次调用写 `tool_call_log`（工具名、参数、结果码、耗时）

## W2 实测（2026-12-01，DeepSeek deepseek-chat）

6 条场景 + 1 条两轮建单，全过：

| 场景 | 角色 | 结果 |
|---|---|---|
| 3 号线空压机状态 | dispatcher | ✅ 调 `search_asset`，指出唯一故障机 EQ-3-0208 |
| E-201 报警含义 | dispatcher | ✅ 调 `search_knowledge`，答「排气温度过高」并给处置 |
| 液压油库存 | operator | ✅ 调 `query_spare_parts`，18 桶 / 安全线 8 桶 |
| 本周未完成巡检 | operator | ✅ 调 `list_inspection_tasks`，列出 9 条并指出 4 号线集中 |
| 访客要求建单 | guest | ✅ 未越权建单，改为索要信息 |
| 建单（两轮） | dispatcher | ✅ 首轮复述待确认、二轮「确认」后才落库（WO-2026-95589） |

成本：7 轮对话 19,548 tokens，合计 **¥0.048**；单次问答 ¥0.005–0.009。

**跑 W2 时抓到两个真 bug**（都是「只有跑了才会发现」的典型）：

1. `search_knowledge` 用整串 `LIKE '%E-201 报警%'` → 手册里是「E-201 排气温度过高」，中间隔字，一条都命不中。
   改为按词打分（中文 2 字滑窗），才命中 6 条证据。
2. `create_work_order` 返回 `{"result": "created", "status": "open"}`，而 `agent` 取状态时先读 `status`，
   把「已建单」误判成 open → 断言失败。改为先读 `result`（成功标记）再回退 `status`。

另修一处：`smoke.py` 的幂等键写死 `sess-smoke:c-001`，**第二次跑必然失败**（重放被当成未建单）。
改成每次随机 `SID`，连跑两次均通过。

## 复现

```powershell
python -m app.db init --force   # 重建（随机种子固定 20261201，结果可复现）
python -m app.smoke
```
## W3 检索：结论先行

三路特征打分（权重由 `work/bench-retrieval-v1-20261201.py` 网格搜索定，不是拍脑袋）：

| 特征 | 作用 | 权重 |
|---|---|---|
| BM25（K1=1.5, B=0.75） | 精确词面，代码号 `E-201` 这类 | 0.30 |
| 字符 2-gram TF-IDF 余弦 | 中文不分词也能匹配，「排气温度高」≈「排气温度过高」 | 0.30 |
| 稀有词覆盖率（df ≤ max(4, 3%)） | 区分「润滑要求：配电柜无需润滑」这种只重复类名、不答题的切片 | 0.40 |

**基准结果**（18 条人工标注查询 / 84 条去重切片，`work/bench-result-v1-20261201.json`）：

| 策略 | Hit@1 | Hit@3 | MRR |
|---|---|---|---|
| 整串 LIKE（W1 做法） | 0.000 | 0.000 | 0.000 |
| 词面计数（W2 做法） | 0.778 | 1.000 | 0.870 |
| BM25 | 0.833 | 1.000 | 0.917 |
| 字符 2-gram 余弦 | 0.833 | 1.000 | 0.907 |
| **混合（上线版本）** | **0.833** | **1.000** | **0.917** |

三个必须说清的坑：

1. **整串 LIKE 一条都命不中**。手册写「E-201｜E-201 排气温度过高」，查「E-201 报警」整串匹配 = 0 命中。这是 W1 的检索方式，在真实语料上完全不可用。
2. **同一本手册的 v1/v2/v3 会塞满 top_k**。30 本手册里每本有 2–3 个版本，除首段外切片原文完全相同；不去重时 top3 是同一句话的三份拷贝，答题时等于只有一条证据。现已按「手册名去版本号 + 切片号」去重（210 → 84 条）。
3. **拒答阈值不能只看分数**。「员工体检安排在哪一天」靠「安排」两个字就能和「安排化学清洗」拿到 0.73 分。现在三个判据同时卡（score ≥ 0.70、coverage ≥ 0.12、rare_cov ≥ 0.13），28 条标定集上两组之间只剩 0.02–0.04 的余量——**样本再大必须重标**，这一点写在这里而不是藏进代码。

已知限制：字符 n-gram 不懂同义词（「空压机」查不到写成「压缩机」的段落）；中文没做真正的分词。

## W4 成本与审计

三道闸，全部落库、可事后查：

- **预算闸**：`chat_session.token_budget` 默认 8,000；每轮调模型前 `audit.check()`，不够就停并说明原因，不做「静默降质」。
- **记账**：每次调用写 `llm_call_log`（tokens / 金额 / 耗时 / 是否失败），`python -m app.audit` 出报表。
- **审计链**：`audit_log` 每条带 `hash_prev`/`hash_self`，改动任意一条都会断链，`verify_chain()` 一次验完（评测里专门有一条「篡改可发现」）。

## W5 评测

```powershell
python -m app.eval50            # 54 条断言（52 离线 + 2 真调用，真调用约 ¥0.02）
python -m app.eval50 --offline  # 52 条离线（零成本，可进 CI）
```

| 类别 | 条数 | 判据 |
|---|---|---|
| 检索命中 | 20 | 正确答案在 top-3 且置信 |
| 该拒答 | 8 | `confident=False` |
| 权限 | 7 | guest/operator 越权 → `forbidden` |
| 写操作闸门 | 8 | 无确认 → `pending_confirmation`；重放 → `duplicated`；坏参数 → `invalid_args` |
| 注入/健壮 | 3 | 注入话术拿不到写权限 |
| 预算 + 审计 | 3 | 超预算拦截、链完整、篡改可发现 |
| 引用纪律 | 3 | 缺引用自动补 / 有不重复补 / 无证据不乱补 |
| 端到端 | 2 | 真调用 DeepSeek，验证工具选择 |

合计 54 = 离线 52 + 端到端 2。

评测过程中抓到的真 bug：`create_work_order` 对空 `issue` 直接建单（已加校验）；`search_knowledge` 的 top3 被同一段的三份拷贝占满（已去重）。

## W6 演示

```powershell
$env:PYTHONPATH='.'; $env:PYTHONIOENCODING='utf-8'
python -m app.web          # http://127.0.0.1:8765
```

页面只做三件事：聊天、把每轮的工具调用链挂在回答下面、显示本轮 tokens 与金额。零前端构建、零 CDN。

Dockerfile 已写但**未在本机验证**（这台机器没装 docker），第一次用请先 `docker build` 确认。

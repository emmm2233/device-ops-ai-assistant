"""SQLite 镜像库：与 sql/schema-mysql.sql 同名同列，供 W1 无依赖跑通。

用法：
    python -m app.db init      # 建库 + 造数（约 3 秒）
    python -m app.db stats     # 看行数
"""
from __future__ import annotations

import json
import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ops.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS asset_category (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  parent_id INTEGER
);
CREATE TABLE IF NOT EXISTS asset (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  category_id INTEGER NOT NULL,
  line TEXT NOT NULL,
  location TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'running',
  install_date TEXT,
  deleted_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS inspection_plan (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  asset_category_id INTEGER NOT NULL,
  cycle_days INTEGER NOT NULL,
  items_json TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS inspection_task (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_id INTEGER NOT NULL,
  asset_id INTEGER NOT NULL,
  due_date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  assignee TEXT,
  finished_at TEXT
);
CREATE TABLE IF NOT EXISTS work_order (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  no TEXT NOT NULL UNIQUE,
  asset_id INTEGER NOT NULL,
  type TEXT NOT NULL,
  priority TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  description TEXT NOT NULL,
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  idempotency_key TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS maintenance_record (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  work_order_id INTEGER,
  asset_id INTEGER NOT NULL,
  action TEXT NOT NULL,
  parts_json TEXT,
  cost REAL NOT NULL DEFAULT 0,
  finished_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spare_part (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  spec TEXT,
  stock INTEGER NOT NULL DEFAULT 0,
  safety_stock INTEGER NOT NULL DEFAULT 0,
  unit TEXT NOT NULL DEFAULT '个'
);
CREATE TABLE IF NOT EXISTS manual_doc (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  model TEXT,
  file_path TEXT NOT NULL,
  pages INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS manual_chunk (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  doc_id INTEGER NOT NULL,
  chunk_no INTEGER NOT NULL,
  content TEXT NOT NULL,
  tokens INTEGER
);
CREATE TABLE IF NOT EXISTS tool_call_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  tool TEXT NOT NULL,
  args_json TEXT NOT NULL,
  result_code TEXT NOT NULL,
  latency_ms INTEGER NOT NULL,
  token_in INTEGER NOT NULL DEFAULT 0,
  token_out INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT,
  before_json TEXT,
  after_json TEXT,
  hash_prev TEXT NOT NULL,
  hash_self TEXT NOT NULL,
  ts TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS llm_call_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  model TEXT NOT NULL,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  ok INTEGER NOT NULL DEFAULT 1,
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_llm_call_session ON llm_call_log(session_id);
CREATE TABLE IF NOT EXISTS chat_session (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'operator',
  token_budget INTEGER NOT NULL DEFAULT 8000,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_active TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

CATEGORIES = ["空压机", "水泵", "风机", "变频器", "配电柜", "冷却塔", "起重设备",
              "输送带", "除尘器", "换热器", "阀门", "电机"]
LINES = ["1号线", "2号线", "3号线", "4号线", "5号线"]
STATUS_CHOICES = ["running"] * 70 + ["idle"] * 15 + ["fault"] * 8 + ["scrapped"] * 2
ASSIGNEES = ["李明", "王强", "张伟", "赵敏", "陈涛", "刘洋", "杨帆", "周杰"]

PART_NAMES = [
    ("P-1001", "空气滤芯", "AF-200", 120, 40, "个"),
    ("P-1002", "油分离器", "OS-88", 26, 10, "个"),
    ("P-1003", "液压油", "L-HM46", 18, 8, "桶"),
    ("P-1004", "轴承", "6208-2RS", 64, 20, "套"),
    ("P-1005", "机械密封", "MS-45", 12, 6, "套"),
    ("P-1006", "变频器风扇", "FAN-24V", 31, 10, "个"),
    ("P-1007", "接触器", "CJX2-2510", 48, 15, "个"),
    ("P-1008", "皮带", "B-1800", 9, 12, "条"),
    ("P-1009", "温度传感器", "PT100", 22, 8, "个"),
    ("P-1010", "润滑油", "32#", 7, 10, "桶"),
]

# 手册语料：按设备类别分册，每册 7 个切片（安全 / 报警 / 保养 / 拆装 / 润滑 / 故障 / 备件）。
# 教训：v1 是 30 本手册共用同一组 5 条报警文本，检索与评测都没有区分度，
# 模型还会自己发现「三本手册对 E-201 定义一致」——数据同质，检索再好也测不出来。
MANUALS: dict[str, list[str]] = {
    "空压机": [
        "安全须知：检修前须断电挂牌（LOTO），并打开储气罐排污阀泄压至 0 MPa；严禁带压拆卸油分桶盖。作业须佩戴护目镜与耐油手套。",
        "报警处置：E-201 排气温度过高（>105℃），检查冷却水流量是否低于 8 m³/h、换热器是否结垢；E-105 油压偏低（<0.15 MPa），检查油滤与油位；E-330 变频器过流，先盘车确认无卡阻。",
        "保养周期：每 500 h 清理空气滤芯，每 2,000 h 更换油滤与油分，每 4,000 h 更换润滑油；每周排放储气罐冷凝水一次。",
        "拆装步骤：更换油分芯时先泄压，拆下回油管（扭矩 18 N·m），取出旧油分芯，清洁密封面后装入新品，回油管回装扭矩 22 N·m。",
        "润滑要求：使用 32# 螺杆机专用油，加注至视镜中线；首次运行 500 h 换油，之后每 4,000 h 或一年一换。",
        "常见故障：排气温度高多因冷却水不足或换热器结垢；油耗大多为油分芯破损或回油管堵塞；异响需检查联轴器弹性体与轴承。",
        "备件规格：空气滤芯 AF-200，油分芯 OS-88，皮带 B-1800；备件库存低于安全线需提前 7 天报计划。",
    ],
    "水泵": [
        "安全须知：检修前关闭进出水阀并排空泵体，电机断电挂牌；高温介质泵须待介质降至 40℃ 以下再拆。",
        "报警处置：P-101 出口压力低，检查吸入管路是否漏气、叶轮是否堵塞；P-205 机械密封泄漏，观察滴漏是否超过 3 滴/分；P-330 电机过载，核对电流是否超过铭牌 1.1 倍。",
        "保养周期：每 1,000 h 检查机械密封与轴承温升，每 3,000 h 更换润滑脂，每半年校验压力表与联锁。",
        "拆装步骤：拆卸泵盖螺栓须对角松开，泵轴与电机对中偏差 ≤0.05 mm；机械密封压盖螺栓扭矩 12 N·m，禁止单边压紧。",
        "润滑要求：轴承使用 2# 锂基脂，加注量为轴承腔 1/3；每 3,000 h 或半年更换一次。",
        "常见故障：流量不足多为吸入管漏气或叶轮磨损；振动超标多为对中不良或轴承损坏；密封频繁泄漏需检查轴向窜量。",
        "备件规格：机械密封 MS-45，轴承 6208-2RS，联轴器弹性块 L-95；密封件属易损件，常备 2 套。",
    ],
    "风机": [
        "安全须知：叶轮未完全停转禁止开仓；检修前断电挂牌并锁定风阀，防止回流风叶自转。",
        "报警处置：F-210 风机振动高（>7.1 mm/s），检查叶轮积灰与地脚螺栓；F-315 轴承温度高（>80℃），检查润滑脂与冷却风道；F-402 风量不足，检查皮带张紧与滤网压差。",
        "保养周期：每月清理叶轮积灰并做动平衡复测，每 2,000 h 检查皮带张紧度（挠度 10–15 mm），每半年更换一次滤网。",
        "拆装步骤：拆叶轮前记录配重块位置，回装时按标记复位；地脚螺栓扭矩 45 N·m，紧固后复测振动值。",
        "润滑要求：轴承用 3# 锂基脂，每 2,000 h 补脂一次，每次 15 g，避免过量导致温升。",
        "常见故障：振动大常因叶轮不平衡或轴承磨损；风量下降多为滤网堵塞或皮带打滑；异响需检查轴承游隙。",
        "备件规格：滤网 FN-600，皮带 B-1800，轴承 6208-2RS；叶轮备件需按型号单独报计划。",
    ],
    "变频器": [
        "安全须知：断电后须等待直流母线电容放电 5 分钟（面板指示灯熄灭）方可开柜；严禁带电插拔控制端子。",
        "报警处置：V-401 过流，检查负载卡阻与加速时间（建议延长至 10 s）；V-402 过压，检查制动电阻与减速时间；V-403 过热，清理柜内风扇滤网，柜温应低于 45℃。",
        "保养周期：每季度清理柜内滤网与散热片，每半年测量母线电容容量（衰减超 20% 需更换），每年紧固一次主回路螺栓。",
        "拆装步骤：更换模块前记录参数组并备份；主回路螺栓扭矩 8 N·m，控制线屏蔽层单端接地。",
        "润滑要求：变频器本身无需润滑；配套电机按电机手册执行。",
        "常见故障：频繁过流多为负载机械卡阻或参数不匹配；过热跳机多为风扇失效或滤网堵塞；显示异常需检查 24V 辅助电源。",
        "备件规格：风扇 FAN-24V，接触器 CJX2-2510，温度传感器 PT100；控制板属长周期备件。",
    ],
    "配电柜": [
        "安全须知：操作须双人作业，一人操作一人监护；验电、放电、接地三步缺一不可，严禁带负荷拉闸。",
        "报警处置：D-101 漏电报警，逐路排查绝缘（<0.5 MΩ 需停运）；D-205 过温报警（>70℃），检查母排螺栓与散热；D-310 缺相，检查熔断器与进线接触器。",
        "保养周期：每季度红外测温一次（接头温差 >15 K 需处理），每半年紧固母排螺栓，每年做一次绝缘电阻测试。",
        "拆装步骤：更换断路器前确认下级停电，母排连接螺栓扭矩 25 N·m，并涂导电膏；相序须复核后再送电。",
        "润滑要求：配电柜无需润滑；操作机构按厂家要求每 2 年加少量硅脂。",
        "常见故障：接头过热多为螺栓松动或接触面氧化；误跳闸需核查整定值与负载匹配；异味多为绝缘老化。",
        "备件规格：接触器 CJX2-2510，熔断器 RT18-32，温度传感器 PT100；备件须同型号同规格。",
    ],
    "冷却塔": [
        "安全须知：登塔作业须系安全带并办理高处作业票；风机断电挂牌，防止自转伤人。",
        "报警处置：C-601 出水温度高，检查填料结垢与布水是否均匀；C-602 水位低，检查补水阀与浮球；C-603 风机振动，检查叶片角度与减速机润滑。",
        "保养周期：每季度清洗填料与集水盘，每半年检查布水器孔口，每年停机检修减速机并更换齿轮油。",
        "拆装步骤：更换填料须分区分层拆装，避免踩踏；风机叶片回装按对角顺序紧固，扭矩 30 N·m。",
        "润滑要求：减速机使用 220# 工业齿轮油，首次 500 h 更换，之后每 2,500 h 更换。",
        "常见故障：冷却能力下降多为填料结垢或布水不均；飘水大需检查收水器；异响多为减速机轴承磨损。",
        "备件规格：填料 PVC-750，收水器 WS-120，齿轮油 220#；填料按塔型定制。",
    ],
    "起重设备": [
        "安全须知：吊装作业须持证上岗，起吊前确认吊具额定载荷；严禁斜拉斜吊与超载，作业半径内禁止站人。",
        "报警处置：Q-101 超载报警，立即落钩并核对载荷；Q-202 限位失效，停机检修行程开关；Q-303 制动下滑量超限（>1/100 额定速度），检查制动器间隙。",
        "保养周期：每班次检查钢丝绳断丝与吊钩防脱装置，每月检查制动器间隙（0.5–1.0 mm），每年做一次载荷试验。",
        "拆装步骤：更换钢丝绳须使用专用放绳架，绳端压板螺栓扭矩 40 N·m，缠绕不少于 3 圈。",
        "润滑要求：钢丝绳使用钢丝绳脂，每季度涂覆一次；车轮轴承每半年补脂 20 g。",
        "常见故障：制动下滑多为闸瓦磨损或间隙过大；溜钩需检查制动弹簧；异响多为车轮啃轨。",
        "备件规格：钢丝绳 6×37-13，制动闸瓦 ZW-200，限位开关 LX-19；吊具须有合格证。",
    ],
    "输送带": [
        "安全须知：清理滚筒粘料必须停机；严禁跨越运行中的输送带，检修须挂牌并锁定启动器。",
        "报警处置：B-201 皮带跑偏，调整尾轮张紧螺栓（左右各 1/4 圈，跑偏量 ≤20 mm）；B-212 打滑，检查张紧力与滚筒包胶；B-233 撕裂报警，立即停机排查异物。",
        "保养周期：每周检查托辊转动与皮带接头，每月调整一次张紧，每季度清理滚筒粘料。",
        "拆装步骤：更换皮带须松开张紧装置并锁定，接头硫化温度 145℃、压力 0.8 MPa、保温 30 分钟。",
        "润滑要求：滚筒轴承每 1,500 h 补 2# 锂基脂 20 g；减速机按冷却塔同规格换油。",
        "常见故障：跑偏多因托辊卡死或落料点偏斜；打滑多为张紧不足或超载；撕裂多为异物卡入。",
        "备件规格：皮带 B-1800，托辊 Φ89×750，打滑开关 DS-1；接头胶料按皮带型号配套。",
    ],
    "除尘器": [
        "安全须知：开仓换袋前须停机并通风置换，粉尘环境禁止明火；佩戴防尘口罩与防静电服。",
        "报警处置：DS-901 压差高（>1,500 Pa），检查滤袋堵塞与脉冲阀；DS-902 排放超标，检查滤袋破损；DS-903 灰斗料位高，安排输灰。",
        "保养周期：每月检查脉冲阀与气包压力（0.4–0.6 MPa），每季度测压差趋势，每 2 年整体换袋。",
        "拆装步骤：换袋须从净气室侧抽出袋笼，避免划伤；袋口卡箍扭矩 8 N·m，装后做荧光粉检漏。",
        "润滑要求：除尘器本体无需润滑；脉冲阀与气缸按厂家要求每半年加少量仪表油。",
        "常见故障：压差高多为滤袋堵塞或脉冲阀失效；排放超标多为滤袋破损或花板密封不良；灰斗搭桥需加装振打。",
        "备件规格：滤袋 Φ130×2000，脉冲阀 DMF-Z-25，袋笼 8 筋；滤袋材质按温度选型。",
    ],
    "换热器": [
        "安全须知：拆检前须隔离并泄压，介质温度降至 40℃ 以下；板换夹紧螺栓松开须对角、分次进行。",
        "报警处置：H-801 温差变小，判断为结垢，安排化学清洗；H-802 压差增大，检查堵塞；H-803 外漏，检查密封垫与板片裂纹。",
        "保养周期：每半年测一次传热系数，每年化学清洗一次（结垢速率高的每半年），每 3 年更换密封垫。",
        "拆装步骤：拆卸板片须编号记录顺序，回装严禁装反；夹紧尺寸按铭牌标注（误差 ±2 mm）。",
        "润滑要求：换热器无需润滑；夹紧螺栓螺纹涂二硫化钼防咬。",
        "常见故障：换热效率下降多为结垢；外漏多为密封垫老化或板片变形；压差大需反冲洗。",
        "备件规格：密封垫 NBR-45，板片 316L；板片与密封垫须同批次配套。",
    ],
    "阀门": [
        "安全须知：带压阀门禁止拆卸填料压盖；高温阀门须待降温；检修前确认上下游已隔离。",
        "报警处置：VV-701 阀门卡涩，检查阀杆锈蚀与填料过紧；VV-702 内漏，检查阀座密封面；VV-703 填料泄漏，均匀压紧压盖（每次 1/4 圈）。",
        "保养周期：每季度活动一次长期不动作阀门，每半年给阀杆加注润滑脂，每年做一次开关行程校验。",
        "拆装步骤：拆卸前标记阀位；螺栓对角紧固，扭矩按 DN 规格（DN100 为 60 N·m）。",
        "润滑要求：阀杆使用二硫化钼润滑脂，每半年加注一次，禁止使用普通黄油。",
        "常见故障：卡涩多为阀杆锈蚀或填料压得过紧；内漏多为密封面划伤；外漏多为填料老化。",
        "备件规格：填料 PTFE-10，密封垫 NBR-45，执行器膜片 MP-3；按 DN 与压力等级配套。",
    ],
    "电机": [
        "安全须知：检修前断电挂牌并做绝缘测试（≥1 MΩ 方可送电）；盘车须确认联轴器已脱开。",
        "报警处置：M-501 绕组温度高（>130℃），检查负载与冷却风道；M-502 绝缘低（<0.5 MΩ），安排烘干；M-503 振动高，检查地脚与轴承。",
        "保养周期：每 2,000 h 检查轴承温度与振动，每 4,000 h 补脂，每年做一次绝缘与直阻测试。",
        "拆装步骤：抽转子前做对中标记；轴承热装温度不超过 120℃；端盖螺栓扭矩 35 N·m。",
        "润滑要求：轴承使用 2# 锂基脂，加注量为轴承腔 1/3 至 1/2，每 4,000 h 更换。",
        "常见故障：温升高多为过载或冷却不良；振动多为轴承磨损或对中不良；绝缘低多为受潮或粉尘。",
        "备件规格：轴承 6208-2RS，温度传感器 PT100，接线盒密封圈 O-120；备件按机座号选型。",
    ],
}


def manual_chunks_for(cat: str, version: int) -> list[str]:
    """同一类别不同版本的手册内容一致，只在首条追加版本说明（保证可追溯）。"""
    body = list(MANUALS[cat])
    if version > 1:
        body[0] = f"（本册为第 {version} 版，替代旧版）" + body[0]
    return body


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(force: bool = False) -> None:
    if force and DB_PATH.exists():
        DB_PATH.unlink()
    conn = connect()
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) c FROM asset").fetchone()["c"] > 0:
        print(f"已存在数据：{DB_PATH}（如需重建用 --force）")
        conn.close()
        return
    seed(conn)
    conn.commit()
    conn.close()
    print(f"建库完成：{DB_PATH}")


def seed(conn: sqlite3.Connection) -> None:
    rnd = random.Random(20261201)

    for name in CATEGORIES:
        conn.execute("INSERT INTO asset_category(name) VALUES (?)", (name,))
    cat_ids = [r["id"] for r in conn.execute("SELECT id FROM asset_category")]

    # 2,000 台设备
    rows = []
    for i in range(1, 2001):
        cat = rnd.choice(cat_ids)
        line = rnd.choice(LINES)
        rows.append((
            f"EQ-{line[0]}-{i:04d}", f"{rnd.choice(CATEGORIES)}{i:03d}", cat, line,
            f"{line}-{rnd.randint(1, 6)}F-{rnd.randint(1, 20)}区",
            rnd.choice(STATUS_CHOICES),
            (date(2015, 1, 1) + timedelta(days=rnd.randint(0, 3600))).isoformat(),
        ))
    conn.executemany(
        "INSERT INTO asset(code,name,category_id,line,location,status,install_date) VALUES (?,?,?,?,?,?,?)", rows)

    # 12 个巡检计划（每类一个）
    for cid in cat_ids:
        conn.execute(
            "INSERT INTO inspection_plan(name,asset_category_id,cycle_days,items_json) VALUES (?,?,?,?)",
            (f"{conn.execute('SELECT name FROM asset_category WHERE id=?', (cid,)).fetchone()['name']}周检",
             cid, 7, json.dumps(["温度", "振动", "异响", "泄漏"], ensure_ascii=False)))

    # 巡检任务：近 4 周，含未完成
    asset_ids = [r["id"] for r in conn.execute("SELECT id FROM asset")]
    plan_rows = conn.execute("SELECT id, asset_category_id FROM inspection_plan").fetchall()
    plan_by_cat = {p["asset_category_id"]: p["id"] for p in plan_rows}
    cat_of = {r["id"]: r["category_id"] for r in conn.execute("SELECT id, category_id FROM asset")}
    today = date(2026, 12, 1)
    tasks = []
    for aid in asset_ids:
        pid = plan_by_cat.get(cat_of[aid])
        if not pid or rnd.random() > 0.35:
            continue
        due = today + timedelta(days=rnd.randint(-21, 6))
        status = "done" if due < today - timedelta(days=7) else rnd.choice(["pending", "done", "running", "missed"])
        tasks.append((pid, aid, due.isoformat(), status,
                      rnd.choice(ASSIGNEES) if status != "pending" else None,
                      (datetime.combine(due, datetime.min.time()) + timedelta(hours=10)).isoformat(timespec="seconds")
                      if status == "done" else None))
    conn.executemany(
        "INSERT INTO inspection_task(plan_id,asset_id,due_date,status,assignee,finished_at) VALUES (?,?,?,?,?,?)", tasks)

    # 备件
    conn.executemany(
        "INSERT INTO spare_part(code,name,spec,stock,safety_stock,unit) VALUES (?,?,?,?,?,?)", PART_NAMES)

    # 5 年工单（约 3 万条）+ 维修记录
    orders, maint = [], []
    start = date(2021, 12, 1)
    for i in range(1, 30001):
        aid = rnd.choice(asset_ids)
        created = datetime.combine(start + timedelta(days=rnd.randint(0, 1825)),
                                   datetime.min.time()) + timedelta(hours=rnd.randint(7, 19))
        typ = rnd.choices(["repair", "maintain", "inspect", "scrap"], weights=[60, 28, 10, 2])[0]
        pri = rnd.choices(["low", "normal", "high", "urgent"], weights=[15, 55, 22, 8])[0]
        desc = {
            "repair": rnd.choice(["异响", "温度偏高", "漏油", "振动超标", "报警 E-201", "报警 E-508"]),
            "maintain": "季度保养：润滑 / 紧固 / 清洁",
            "inspect": "例行巡检发现异常",
            "scrap": "达到报废年限，申请报废",
        }[typ]
        no = f"WO-{created.year}-{i:05d}"
        orders.append((no, aid, typ, pri, rnd.choice(["done", "done", "done", "closed"]),
                       desc, rnd.choice(ASSIGNEES), created.isoformat(sep=" "), f"seed-{i}"))
        if typ in ("repair", "maintain") and rnd.random() < 0.8:
            parts = rnd.sample(PART_NAMES, k=rnd.randint(0, 2))
            maint.append((i, aid, "维修" if typ == "repair" else "保养",
                          json.dumps([{"code": p[0], "name": p[1], "qty": rnd.randint(1, 3)} for p in parts],
                                     ensure_ascii=False),
                          round(rnd.uniform(0, 4200), 2),
                          (created + timedelta(days=rnd.randint(0, 5))).isoformat(sep=" ")))
    conn.executemany(
        "INSERT INTO work_order(no,asset_id,type,priority,status,description,created_by,created_at,idempotency_key) "
        "VALUES (?,?,?,?,?,?,?,?,?)", orders)
    conn.executemany(
        "INSERT INTO maintenance_record(work_order_id,asset_id,action,parts_json,cost,finished_at) VALUES (?,?,?,?,?,?)",
        maint)

    # 30 份手册 + 切片（按类别分册，每册 7 段）
    for d in range(1, 31):
        cat = CATEGORIES[(d - 1) % len(CATEGORIES)]
        cur = conn.execute(
            "INSERT INTO manual_doc(title,model,file_path,pages) VALUES (?,?,?,?)",
            (f"{cat} 操作与维护手册（第 {d} 版）", f"{cat[:2]}-{200 + d}", f"manuals/{cat}-{d}.pdf", 48))
        doc_id = cur.lastrowid
        for n, text in enumerate(manual_chunks_for(cat, d), start=1):
            conn.execute(
                "INSERT INTO manual_chunk(doc_id,chunk_no,content,tokens) VALUES (?,?,?,?)",
                (doc_id, n, text, len(text) // 2))

    # 会话样例
    conn.execute("INSERT INTO chat_session(id,user_id,role) VALUES ('sess-demo','u-001','dispatcher')")


def stats() -> None:
    conn = connect()
    tables = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for t in tables:
        c = conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
        print(f"{t:22s} {c:>7,}")
    conn.close()


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "init"
    if cmd == "init":
        init(force="--force" in sys.argv)
    elif cmd == "stats":
        stats()
    else:
        print(__doc__)

-- 设备运维 AI 助手 · 领域模型 DDL（MySQL 8.0）
-- W1 交付物：11 张表。SQLite 镜像见 app/db.py（字段名保持一致，便于本地跑通）
-- 约定：
--   1) 所有金额单位「元」，DECIMAL(12,2)
--   2) 所有时间 DATETIME(3)，默认 CURRENT_TIMESTAMP(3)
--   3) 软删除统一 deleted_at，业务查询必须带 deleted_at IS NULL
--   4) 枚举用 VARCHAR + CHECK，不用 MySQL ENUM（迁移友好）

SET NAMES utf8mb4;

CREATE TABLE asset_category (
  id            BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name          VARCHAR(64)  NOT NULL,
  parent_id     BIGINT       NULL,
  created_at    DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  UNIQUE KEY uk_category_name (name),
  KEY idx_category_parent (parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='设备分类（树形）';

CREATE TABLE asset (
  id            BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code          VARCHAR(32)  NOT NULL COMMENT '设备编号，如 KC-3L-0001',
  name          VARCHAR(128) NOT NULL,
  category_id   BIGINT       NOT NULL,
  line          VARCHAR(32)  NOT NULL COMMENT '产线：1号线/2号线/3号线/4号线/5号线',
  location      VARCHAR(128) NOT NULL,
  status        VARCHAR(16)  NOT NULL DEFAULT 'running'
                CHECK (status IN ('running','idle','fault','scrapped')),
  install_date  DATE         NULL,
  deleted_at    DATETIME(3)  NULL,
  created_at    DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  UNIQUE KEY uk_asset_code (code),
  KEY idx_asset_cat (category_id),
  KEY idx_asset_line_status (line, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='设备台账';

CREATE TABLE inspection_plan (
  id                 BIGINT      NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name               VARCHAR(128) NOT NULL,
  asset_category_id  BIGINT      NOT NULL,
  cycle_days         INT         NOT NULL COMMENT '周期（天）',
  items_json         JSON        NOT NULL COMMENT '巡检项数组',
  enabled            TINYINT(1)  NOT NULL DEFAULT 1,
  created_at         DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  KEY idx_plan_cat (asset_category_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='巡检计划';

CREATE TABLE inspection_task (
  id           BIGINT      NOT NULL AUTO_INCREMENT PRIMARY KEY,
  plan_id      BIGINT      NOT NULL,
  asset_id     BIGINT      NOT NULL,
  due_date     DATE        NOT NULL,
  status       VARCHAR(16) NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending','running','done','missed')),
  assignee     VARCHAR(64) NULL,
  finished_at  DATETIME(3) NULL,
  KEY idx_task_asset (asset_id),
  KEY idx_task_due_status (due_date, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='巡检任务';

CREATE TABLE work_order (
  id           BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
  no           VARCHAR(32)  NOT NULL COMMENT '工单号 WO-YYYY-NNNN',
  asset_id     BIGINT       NOT NULL,
  type         VARCHAR(16)  NOT NULL CHECK (type IN ('repair','maintain','inspect','scrap')),
  priority     VARCHAR(8)   NOT NULL CHECK (priority IN ('low','normal','high','urgent')),
  status       VARCHAR(16)  NOT NULL DEFAULT 'open'
               CHECK (status IN ('open','processing','done','closed','cancelled')),
  description  TEXT         NOT NULL,
  created_by   VARCHAR(64)  NOT NULL,
  created_at   DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  idempotency_key VARCHAR(96) NULL COMMENT '幂等键：session_id + tool_call_id',
  UNIQUE KEY uk_wo_no (no),
  UNIQUE KEY uk_wo_idem (idempotency_key),
  KEY idx_wo_asset (asset_id),
  KEY idx_wo_status_created (status, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='工单';

CREATE TABLE maintenance_record (
  id             BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
  work_order_id  BIGINT       NULL,
  asset_id       BIGINT       NOT NULL,
  action         VARCHAR(32)  NOT NULL COMMENT '保养/维修/更换/校准',
  parts_json     JSON         NULL COMMENT '[{code,name,qty}]',
  cost           DECIMAL(12,2) NOT NULL DEFAULT 0,
  finished_at    DATETIME(3)  NOT NULL,
  KEY idx_mr_asset_time (asset_id, finished_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='维修/保养记录';

CREATE TABLE spare_part (
  id             BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code           VARCHAR(32)  NOT NULL,
  name           VARCHAR(128) NOT NULL,
  spec           VARCHAR(128) NULL,
  stock          INT          NOT NULL DEFAULT 0,
  safety_stock   INT          NOT NULL DEFAULT 0,
  unit           VARCHAR(16)  NOT NULL DEFAULT '个',
  UNIQUE KEY uk_part_code (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='备件库存';

CREATE TABLE manual_doc (
  id         BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
  title      VARCHAR(160) NOT NULL,
  model      VARCHAR(64)  NULL,
  file_path  VARCHAR(255) NOT NULL,
  pages      INT          NULL,
  created_at DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='设备手册';

CREATE TABLE manual_chunk (
  id         BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
  doc_id     BIGINT       NOT NULL,
  chunk_no   INT          NOT NULL,
  content    MEDIUMTEXT   NOT NULL,
  tokens     INT          NULL,
  embedding  VECTOR(1024) NULL COMMENT 'pgvector/MySQL 9 才有的向量列；W3 再定，先留空',
  KEY idx_chunk_doc (doc_id, chunk_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='手册切片（RAG 用）';

CREATE TABLE tool_call_log (
  id          BIGINT      NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_id  VARCHAR(64) NOT NULL,
  tool        VARCHAR(64) NOT NULL,
  args_json   JSON        NOT NULL,
  result_code VARCHAR(32) NOT NULL COMMENT 'ok/empty/forbidden/error',
  latency_ms  INT         NOT NULL,
  token_in    INT         NOT NULL DEFAULT 0,
  token_out   INT         NOT NULL DEFAULT 0,
  cost        DECIMAL(10,6) NOT NULL DEFAULT 0,
  created_at  DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  KEY idx_tcl_session (session_id, created_at),
  KEY idx_tcl_tool (tool)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='工具调用留痕（审计与成本）';

CREATE TABLE audit_log (
  id          BIGINT      NOT NULL AUTO_INCREMENT PRIMARY KEY,
  actor       VARCHAR(64) NOT NULL,
  action      VARCHAR(64) NOT NULL COMMENT 'tool.create_work_order 等',
  target      VARCHAR(128) NULL,
  before_json JSON        NULL,
  after_json  JSON        NULL,
  hash_prev   CHAR(64)    NOT NULL,
  hash_self   CHAR(64)    NOT NULL COMMENT 'sha256(hash_prev + 本行规范化 JSON)',
  ts          DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  KEY idx_audit_actor (actor, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='审计日志（哈希链，防篡改）';

CREATE TABLE chat_session (
  id          VARCHAR(64) NOT NULL PRIMARY KEY,
  user_id     VARCHAR(64) NOT NULL,
  role        VARCHAR(16) NOT NULL DEFAULT 'operator'
              CHECK (role IN ('guest','operator','dispatcher','admin')),
  token_budget INT        NOT NULL DEFAULT 8000,
  created_at  DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  last_active DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  KEY idx_cs_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='会话（含角色与 token 预算）';

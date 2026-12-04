-- 001_init.sql — 事件上报与众验系统 1.0 原型 schema
-- 与设计文档（TrafficEventPlatform.md 4.2）的差异：
--   1. 原型暂不做分区（生产引入 pg_partman 按 created_at 月分区）；
--   2. event 增加 reporter_uid 列，支撑"上报者本人不产生计分"规则（文档 2.3）；
--   3. outbox 为独立表，生产环境由 Worker 投递 PGMQ（原型以日志消费模拟）。

CREATE SCHEMA IF NOT EXISTS evt;

-- 事件类型字典：运营配置驱动
CREATE TABLE evt.event_type (
    code        text PRIMARY KEY,
    name        text NOT NULL,
    default_ttl interval NOT NULL,
    severity    smallint NOT NULL DEFAULT 1
);

-- 事件主表（聚合根的持久化形态）
CREATE TABLE evt.event (
    id                bigserial PRIMARY KEY,
    type_code         text NOT NULL REFERENCES evt.event_type (code),
    source            text NOT NULL,                    -- USER / MINED / PARTNER
    status            text NOT NULL DEFAULT 'ACTIVE',  -- ACTIVE/EXPIRED/REJECTED/RESOLVED/MERGED
    geom              geography(Point, 4326) NOT NULL,
    h3_res9           bigint NOT NULL,                  -- 判重 / 周边粗筛
    h3_res8           bigint NOT NULL,                  -- 路线走廊粗筛
    road_segment_id   text,
    direction         smallint,
    occurred_at       timestamptz NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    expire_at         timestamptz NOT NULL,
    last_confirmed_at timestamptz,
    score             real NOT NULL DEFAULT 0,
    report_count      integer NOT NULL DEFAULT 0,
    confirm_count     integer NOT NULL DEFAULT 0,
    deny_count        integer NOT NULL DEFAULT 0,
    reporter_uid      bigint,
    metadata          jsonb,
    evidence          jsonb
);

-- 众验投票表：一人一票由唯一约束保证
CREATE TABLE evt.event_verdict (
    id          bigserial PRIMARY KEY,
    event_id    bigint NOT NULL REFERENCES evt.event (id) ON DELETE CASCADE,
    uid         bigint NOT NULL,
    verdict     text NOT NULL,                          -- CONFIRM / DENY
    geom        geography(Point, 4326),
    weight      real NOT NULL,                          -- 距离权重，写入时固化
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (event_id, uid)
);

-- 原始上报审计表
CREATE TABLE evt.event_report (
    id              bigserial PRIMARY KEY,
    payload         jsonb NOT NULL,
    result          text NOT NULL,                      -- NEW / MERGED / DUPLICATE
    target_event_id bigint REFERENCES evt.event (id),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Outbox：事件状态变更与业务写入同事务，Worker 异步消费
CREATE TABLE evt.outbox (
    id           bigserial PRIMARY KEY,
    event_id     bigint NOT NULL,
    kind         text NOT NULL,                         -- CREATED/MERGED/VERDICT/EXPIRED/RESOLVED
    payload      jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);

-- 热路径索引：全部限定 ACTIVE 部分索引（含空间索引：瓦片与区域查询不触碰终态死行）
CREATE INDEX idx_event_res9_type_active ON evt.event (h3_res9, type_code) WHERE status = 'ACTIVE';
CREATE INDEX idx_event_res8_active      ON evt.event (h3_res8)             WHERE status = 'ACTIVE';
CREATE INDEX idx_event_expire_active    ON evt.event (expire_at)           WHERE status = 'ACTIVE';
CREATE INDEX idx_event_geom_active      ON evt.event USING gist (geom)     WHERE status = 'ACTIVE';
CREATE INDEX idx_event_segment_active   ON evt.event (road_segment_id)
    WHERE road_segment_id IS NOT NULL AND status = 'ACTIVE';
CREATE INDEX idx_verdict_event          ON evt.event_verdict (event_id, created_at);
CREATE INDEX idx_outbox_unprocessed     ON evt.outbox (id) WHERE processed_at IS NULL;

-- 种子：事件类型字典（文档 2.1 示例值）
INSERT INTO evt.event_type (code, name, default_ttl, severity) VALUES
    ('JAM',          '拥堵',       interval '30 minutes', 1),
    ('ACCIDENT',     '交通事故',   interval '90 minutes', 3),
    ('ROAD_CLOSED',  '封路',       interval '24 hours',   3),
    ('CONTROL',      '交通管制',   interval '12 hours',   3),
    ('CONSTRUCTION', '施工',       interval '7 days',     2),
    ('HAZARD',       '路面危险物', interval '60 minutes', 3),
    ('WEATHER',      '恶劣天气',   interval '2 hours',    2),
    ('POLICE',       '警查',       interval '30 minutes', 1),
    ('EVENT',        '大型活动',   interval '24 hours',   1)
ON CONFLICT DO NOTHING;

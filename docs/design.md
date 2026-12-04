# 交通事件上报与众验系统（Traffic Event Platform）设计

| 项目 | 说明 |
| ---- | ---- |
| 文档版本 | 1.2（与 event-platform 1.0 原型实现同步） |
| 系统定位 | MobilityOS 之上的交通事件上报、透出与众验子系统 |
| 数据底座 | PostgreSQL + PostGIS + H3 + pg_cron + PGMQ（复用 PG-GEO 集群） |
| 上游依赖 | MobilityOS：OSR 路网、Martin 瓦片、WebSocket Gateway、MapLibre |
| 更新日期 | 2026-12-02 |

**本文结构**：第 1 章给出定位、原则与总体架构；第 2 章定义事件领域模型（生命周期、计分、合并）；第 3 章为主要接口设计；第 4 章为存储设计；第 5 章为数据整体流向；第 6–7 章说明集成边界与扩展性。

---

## 1 系统定位与设计原则

### 1.1 功能范围

本系统围绕两类核心对象展开：**上报**（事件如何产生）与**众验**（事件如何被验证、裁决与消亡）。四个功能能力均由此派生：

| 能力 | 说明 | 对应章节 |
| ---- | ---- | ---- |
| 实时上报（含自动失效） | C 端用户上报交通事件；事件按类型 TTL 自动失效，可被确认续期 | 2.2、3.2 |
| 路线透出与周边召回 | 按路线 segment 直连透出路上的事件（主形态）；可选沿路线几何的周边走廊召回（可降级） | 3.4 |
| 底图层级透出 | 事件层以瓦片协议按缩放层级查询：低层级聚合、高层级明细（LOD） | 3.5 |
| 实时众验 | C 端用户确认/否决；平台挖掘的启发式事件（疑似封路、事故、活动等）以弱透出接入同一众验链路裁决 | 2.3、3.3、3.4、3.7 |

用户模块、接口鉴权、限流、微服务部署等作为基础公共设施，不在本文范围内。

### 1.2 设计原则

**事件即数据，而非消息流。** 事件是带生命周期状态机、TTL 与置信度分数的一等数据，权威存储落在 PostgreSQL，不引入独立事件总线或搜索引擎。

**透出即众验。** 路线召回与瓦片透出的同时就是众验任务的下发通道（透出结果携带 `needs_verification` 标记），不单独建设"验证任务"子系统，也不设独立的众验任务接口：MINED 低置信事件以弱透出进入召回结果（置底 + 待验证标记），按位置的下发走区域查询接口的待验证过滤。

**空间索引两级复用。** H3 负责判重、聚类、层级聚合与粗筛；PostGIS 负责走廊精筛与瓦片几何。与 MobilityOS 派单候选集的"粗筛 + 精筛"是同一套模式。

**勿增实体。** 不引入 Redis、Kafka、Elasticsearch。异步任务用 PGMQ，实时通知用 LISTEN/NOTIFY，定时任务用 pg_cron，瓦片服务复用 Martin。底座全部落在 PG-GEO 集群与既有网关上。

### 1.3 业界参考

公开可参考的实现与机制：Waze 的社区事件上报、附近用户确认与事件随时间自动衰减消失的机制；Uber 的 H3 多分辨率空间索引与父桶归并聚合（近似层级嵌套）；Google Maps 事件卡片的"仍在 / 已解除"确认交互。本文借鉴的要点为：衰减式生命周期、位置加权众验、瓦片缩放层级到网格分辨率的映射。

### 1.4 总体架构

参与方与数据流概括：乘客 / 司机 App 与平台挖掘服务经 `POST /v1/events` 写入事件（挖掘事件携带 source = MINED 与证据载荷）；Event Service 承担上报合并、众验裁决与查询服务，权威数据落在 PG-GEO 事件库（PostGIS + H3）。透出三路：路线召回与区域查询走 API，瓦片走 JSON 数据源接口（上层瓦片服务叠加）。事件状态变更经 outbox 异步化：一路唤醒 WebSocket Gateway 向区域订阅用户广播，一路将终态结论回流挖掘服务做标注（1.0 原型为进程内后台循环，生产换 PGMQ Worker / pg_cron）。

---

## 2 领域模型

### 2.1 事件类型与来源

事件类型走字典表配置化，新增类型不改代码。示例初始集合与默认参数：

| 类型 code | 名称 | 默认 TTL | 严重度 |
| ---- | ---- | ---- | ---- |
| JAM | 拥堵 | 30 分钟 | 低 |
| ACCIDENT | 交通事故 | 90 分钟 | 高 |
| ROAD_CLOSED | 封路 | 24 小时 | 高 |
| CONTROL | 交通管制 | 12 小时 | 高 |
| CONSTRUCTION | 施工 | 7 天 | 中 |
| HAZARD | 路面危险物 | 60 分钟 | 高 |
| WEATHER | 恶劣天气 | 2 小时 | 中 |
| POLICE | 警查 | 30 分钟 | 低 |
| EVENT | 大型活动 | 24 小时 | 低 |

*（示例值，运营配置化）*

来源分三类，基础置信度不同：

| 来源 source | 说明 | 基础置信度 |
| ---- | ---- | ---- |
| USER | C 端用户上报 | 0.5 |
| MINED | 平台启发式挖掘（轨迹停滞、绕行率异常、订单取消聚集等） | 0.3 |
| PARTNER | 官方或合作方接入（交管广播等） | 0.7 |

MINED 事件初始置信度低于透出阈值，透出降权并优先进入众验队列；PARTNER 事件可配置为免验直出。

### 2.2 生命周期与自动失效

事件采用显式状态机，自动失效是核心机制而非附属功能：

全部迁移从 ACTIVE 出发：

| 迁移 | 触发条件 | 结果 |
| ---- | ---- | ---- |
| ACTIVE → ACTIVE | 有效 CONFIRM | `expire_at` 刷新为 now + default_ttl，事件续命 |
| ACTIVE → EXPIRED | TTL 到期 | 到期扫描（生产 pg_cron；原型为进程内后台循环，每 30 秒） |
| ACTIVE → REJECTED | deny 达关闭阈值 | 独立用户 deny ≥ 3 且 confirm < 1 |
| ACTIVE → RESOLVED | 上报者撤回 / 官方解除 | 终态 |
| ACTIVE → MERGED | 判重并入既有事件 | 审计语义，原始记录保留于 event_report |

裁决参数（示例值，配置化）：

| 参数 | 规则 | 说明 |
| ---- | ---- | ---- |
| 初始 TTL | `expire_at = created_at + type.default_ttl` | 按类型配置 |
| 续期 | 每次有效 CONFIRM 将 `expire_at` 重置为 `now + default_ttl` | 事件仍存在则被持续续命 |
| 最长存活 | 7 天 | 防止永久事件 |
| deny 关闭 | 独立用户 deny ≥ 3 且 confirm < 1 | 先降权再关闭，防误杀 |
| 透出阈值 | score ≥ 1.0 | MINED 事件默认低于此值 |
| 待验证判定 | score < 2 或 `last_confirmed_at` 距今超过 2 × TTL | 透出结果携带 `needs_verification` 标记，供客户端渲染验证卡片 |

终态事件（EXPIRED / REJECTED / RESOLVED / MERGED）不可逆，保留用于审计、反作弊分析与挖掘模型回流，不参与任何透出查询（透出查询统一带 `status = ACTIVE` 过滤）。

### 2.3 众验计分模型

计分用于透出排序与裁决，采用简单的可解释公式，不做机器学习：

```
score = base(source) + Σ w_dist(v) × (+1 | −1) − λ × age(event)
```

其中 `v` 为单条众验记录，`w_dist` 为验证者位置权重：验证位置与事件距离 500 m 内权重 1.0，500 m–2 km 权重 0.5，超过 2 km 权重 0.2（示例值）；`age` 为自 `last_confirmed_at` 起的小时数，`λ` 为时间衰减系数。同一用户对同一事件仅计一票（唯一约束），且上报者本人对自己的事件不产生计分。

### 2.4 上报判重与合并

同一事件被多人先后上报是常态，逐条独立透出会造成刷屏。上报时在 ACTIVE 事件中做判重：

1. 线性事件（封路、施工等带 `road_segment_id`）优先按路段判重。
2. 其余事件按 H3（res 9）k-ring=1 邻域 + 同类型 + 时间窗（默认 10 分钟内发生的）判重。
3. 命中则并入既有事件：`report_count` 增加并按来源叠加计分，返回既有 `event_id`（响应标记 `merged = true`）。
4. 未命中则新建事件。

被并入的记录在 `event_report` 中保留原始载荷与指向，可追溯；MERGED 状态仅用于标注"该新建尝试实为并入"的审计语义，不产生独立的透出事件。

---

## 3 接口设计

### 3.1 接口总览

| 方法 | 路径 | 用途 |
| ---- | ---- | ---- |
| POST | `/v1/events` | 事件上报（用户 / 挖掘 / 合作方统一入口） |
| POST | `/v1/events/{id}/verdicts` | 众验提交（CONFIRM / DENY） |
| POST | `/v1/events/{id}/withdraw` | 上报者撤回 |
| GET | `/v1/events/{id}` | 事件详情（透出卡片数据） |
| POST | `/v1/route/events` | 路线召回：主形态 segment 直连透出路上的事件；可选周边走廊（可降级） |
| GET | `/v1/tiles/{z}/{x}/{y}` | 瓦片协议查询（JSON 数据源：低层级聚合计数、高层级事件明细） |

### 3.2 事件上报

`POST /v1/events`，主要参数：

| 参数 | 类型 | 说明 |
| ---- | ---- | ---- |
| type | string | 事件类型 code，见 2.1 |
| location | lng/lat | 事件发生位置 |
| occurred_at | timestamp | 观察到的时间，缺省为当前时间 |
| road_segment_id | string? | 关联 OSR 路段（线性事件建议携带） |
| direction | int? | 行驶方向（0–255 度，影响判重与透出匹配） |
| note | string? | 文字备注 |
| metadata | object? | 扩展载荷：图片引用、车道、天气等 |
| source | string | USER（默认）/ MINED / PARTNER，网关侧管控 |
| evidence | object? | 挖掘事件携带的证据摘要（停滞轨迹统计、绕行率等） |

行为：执行 2.4 判重流程，事务内完成事件写入或并入、outbox 事件写入；响应返回 `event_id`、`merged`、`expire_at` 与当前 `score`。上报频控与基础反作弊（同人高频上报、坐标跳变）由网关与事件服务的简单规则承担，后续可接 MobilityOS 风控模块。

### 3.3 众验提交

`POST /v1/events/{id}/verdicts`，主要参数：

| 参数 | 类型 | 说明 |
| ---- | ---- | ---- |
| verdict | enum | CONFIRM / DENY |
| location | lng/lat | 提交时用户位置，参与距离权重 |
| note | string? | 备注 |

行为：事务内写入 `event_verdict`（同事件同人唯一约束），按 2.3 更新 score；CONFIRM 触发 2.2 续期规则，DENY 达关闭阈值则状态迁移 REJECTED。响应返回事件当前 `status`、`score`、`expire_at`。

### 3.4 路线召回（主形态）与道路周边召回（可选，可降级）

`POST /v1/route/events`，一个接口、参数区分两种形态：

| 参数 | 类型 | 说明 |
| ---- | ---- | ---- |
| segment_ids | 路线 segment 序列（必填） | 路线的权威表达，来自 OSR 规划结果 |
| route | 坐标点串（可选） | 路线几何，周边形态启用条件之一 |
| corridor_m | int，默认 0 | 0 = 仅路线直连；> 0 = 启用周边走廊 |

**主形态（路线召回，优先实现）**：事件挂在路线的 segment 上即透出——`road_segment_id = ANY(segment_ids)` 整数 JOIN，命中 ACTIVE 部分索引，零几何计算。响应中 `on_route = true`，排序最前。

**可选形态（道路周边召回）**：`corridor_m > 0` 且调用方提供路线几何时，在路线两侧 corridor 米范围内扩展召回（离散化 + H3 粗筛 + `ST_DWithin` 精筛），扩展事件 `on_route = false` 置底。**降级语义**：corridor_m > 0 但未提供几何时，自动退化为仅路线直连——周边能力永远不阻塞主形态。

MINED 低置信事件以**弱透出**进入两种形态的结果（排序置底、携带 `weak_expose` 标记）——它是挖掘事件进入众验链路的入口，缺了会陷入"低分不透出 → 无人验证 → 分数不上"的死锁。每项携带 `expire_at`、`score`、`needs_verification` 标记。

### 3.5 瓦片协议查询（JSON 数据源形态）

`GET /v1/tiles/{z}/{x}/{y}`，XYZ 协议参数，z 决定聚合粒度（LOD）。**本系统定位为底层数据源**：支持瓦片协议的空间查询语义（z/x/y → 瓦片包围盒），返回 JSON 形态的聚合计数或事件列表；完整 MVT 瓦片由上层瓦片服务叠加渲染（Martin 函数图层或等效组件）：

| 瓦片层级 z | H3 网格 | 返回内容 |
| ---- | ---- | ---- |
| z ≤ 12 | 映射 res 4/6/8 | 聚合分支：H3 父桶计数与类型分布（桶中心坐标、cell id） |
| z ≥ 13 | res 9 / 精确几何 | 明细分支：逐事件条目（含 needs_verification / weak_expose 标记） |

聚合分支在库内执行（`ST_TileEnvelope` 圈定范围 + `h3_cell_to_parent` group by，依赖库内 h3 扩展），明细分支为 GIST 部分索引范围查询。上层瓦片服务可直接消费该 JSON 接口，也可以复用同一条 SQL 语义在 Martin 中实现 MVT 输出。

压测结论（benchmark-report.md）：低层级瓦片聚合的扫描量与活跃集成正比，高并发下数据库 CPU 饱和（z8 全城瓦片单次约 13ms，200 并发时吞吐上限约 58 QPS）。生产对策：z ≤ 11 瓦片物化聚合（pg_cron 周期刷新）或 CDN 短 TTL 缓存，瓦片与在线库解耦。

底图本身（道路、行政区、水系）由 MobilityOS Map Platform 的 PMTiles 静态底图提供，本系统只提供事件叠加数据。

### 3.6 众验任务的下发

不设独立的众验任务接口，下发收敛到透出链路：**路线召回**（3.4，`needs_verification` 标记随透出携带，覆盖导航用户——含主形态路上的与可选形态周边的事件）。众验触达的完整闭环：透出携带标记 → 客户端渲染验证卡片 → `POST /v1/events/{id}/verdicts`。

点周边查询（GET /v1/events）已从接口面移除；不在导航路线上的事件（行人上报、低导航流量区域）的下发，后续经 WebSocket 区域推送携带事件数据、或专门的验证任务接口补位，当前版本不预设。若未来众验演化为带配额、奖励与推送策略的任务系统，再评估独立任务域。

### 3.7 挖掘事件接入

平台挖掘服务产生的启发式事件（疑似封路、疑似事故、大型活动等）通过 `POST /v1/events`（`source = MINED` + `evidence`）进入统一链路，与用户上报共用同一套数据模型、计分与裁决规则。差异仅两点：基础置信度低（0.3，初始低于透出阈值）；透出走 3.4 的弱透出通道（置底排序 + `pending_verification` 标记），通过众验提分后进入正常透出。挖掘服务可对同一 cluster 再次上报，按 2.4 合并语义携带新证据。

### 3.8 事件详情与撤回

`GET /v1/events/{id}` 返回单事件透出卡片数据（类型、位置、状态、score、计票摘要、metadata）。`POST /v1/events/{id}/withdraw` 供上报者撤回自己的事件，状态迁移 RESOLVED。

---

## 4 数据存储设计

### 4.1 集群归属与选型

> 选型：复用 MobilityOS PG-GEO 集群（PostgreSQL + PostGIS + H3），事件库独立 schema

事件数据与地理空间数据同属空间访问模式，直接落在 PG-GEO 集群的独立 schema 中；负载增长后可平移为独立集群（逻辑复制迁出），不改变任何接口与模型。

### 4.2 表设计

**event（事件主表）**：事件的一等实体，空间列与生命周期列均带冗余。1.0 原型不分区（生产引入 pg_partman 按 `created_at` 月分区，届时主键改为 `(id, created_at)`）；`reporter_uid` 支撑"上报者本人不产生计分"规则（2.3）：

```sql
CREATE TABLE evt.event (
    id                bigserial     NOT NULL PRIMARY KEY,
    type_code         text          NOT NULL,              -- FK 语义 -> evt.event_type.code
    source            text          NOT NULL,              -- USER / MINED / PARTNER
    status            text          NOT NULL DEFAULT 'ACTIVE',
    geom              geography(Point, 4326) NOT NULL,     -- 事件位置
    h3_res9           bigint        NOT NULL,              -- 判重 / 周边粗筛
    h3_res8           bigint        NOT NULL,              -- 路线走廊粗筛
    road_segment_id   text,                                -- 路网 segment（线性事件，见下方命名说明）
    direction         smallint,                            -- 行驶方向 0–255
    occurred_at       timestamptz   NOT NULL,              -- 观察到的时间
    created_at        timestamptz   NOT NULL DEFAULT now(),
    expire_at         timestamptz   NOT NULL,              -- TTL 到期时间（从 occurred_at 起算）
    last_confirmed_at timestamptz,                         -- 最近有效确认
    score             real          NOT NULL DEFAULT 0,     -- 众验计分
    report_count      integer       NOT NULL DEFAULT 0,     -- 并入的上报数
    confirm_count     integer       NOT NULL DEFAULT 0,
    deny_count        integer       NOT NULL DEFAULT 0,
    reporter_uid      bigint,                               -- 上报者（本人不计分）
    metadata          jsonb,                               -- 扩展载荷
    evidence          jsonb                                -- 挖掘证据摘要
);

-- 全部热路径索引均为 ACTIVE 部分索引（含空间索引）
CREATE INDEX ON evt.event (h3_res9, type_code) WHERE status = 'ACTIVE';  -- 判重合并
CREATE INDEX ON evt.event (h3_res8)          WHERE status = 'ACTIVE';  -- 路线走廊粗筛
CREATE INDEX ON evt.event (expire_at)        WHERE status = 'ACTIVE';  -- TTL 扫描
CREATE INDEX ON evt.event (road_segment_id)
    WHERE road_segment_id IS NOT NULL AND status = 'ACTIVE';           -- 线性事件关联
CREATE INDEX ON evt.event USING gist (geom)  WHERE status = 'ACTIVE';  -- 空间精筛 / 瓦片
```

> **命名说明：`road_segment_id` vs OSM `way_id`**。OSM 的 way 是制图单元（画图人
> 如何划分折线），segment 是路网分析单元（交叉点切分后的可行驶边，OSRM/Valhalla/OSR
> 等路由引擎的术语）。本系统的事件挂**路网 segment**（OSR 规划输出的最小单元，与 way
> 为 n:1 映射）。1.0 原型尚未接入 OSR 路网，线性事件与召回的 segment_id **临时借用
> OSM way_id**（`planet_osm_line.osm_id`）；接入 OSR 后替换为真正的 segment 标识，
> 字段语义不变。
>
> 压测修正（见 benchmark-report.md 发现 2）：空间索引最初建为全表索引，导致瓦片与大半径区域
> 查询随总量线性劣化（终态死行进入扫描集）；改为 ACTIVE 部分索引后，大半径查询吞吐翻倍。
>
> 活跃过滤语义为 `status = 'ACTIVE' AND expire_at > now()` 的组合：status 挡住
> REJECTED/RESOLVED 未到期事件（纯 expire 过滤会把已否决事件透出），expire_at
> 挡住 TTL 扫描窗口内的滞留行（扫描是异步的，生产 pg_cron 每分钟，滞留为分钟级）。
> 注：`WHERE expire_at > now()` 的部分索引被 PostgreSQL 禁止（谓词必须 IMMUTABLE），
> 故过期条件只存在于查询谓词而非索引谓词——索引层由 ACTIVE 部分索引承担物化边界。

**event_verdict（众验投票表）**：一人一票由唯一约束保证，是计分重算与反作弊分析的事实来源：

```sql
CREATE TABLE evt.event_verdict (
    id          bigserial     NOT NULL PRIMARY KEY,
    event_id    bigint        NOT NULL,
    uid         bigint        NOT NULL,                -- 网关注入的用户标识
    verdict     text          NOT NULL,                -- CONFIRM / DENY
    geom        geography(Point, 4326),                -- 提交时用户位置
    weight      real          NOT NULL,                -- 距离权重，写入时固化
    created_at  timestamptz   NOT NULL DEFAULT now(),
    UNIQUE (event_id, uid)                             -- 一人一票
);

CREATE INDEX ON evt.event_verdict (event_id, created_at);
```

> 注意：若写入量增长需分区，应采用 `PARTITION BY HASH (event_id)`——唯一约束已包含分区键，语法仍成立；按时间分区则唯一约束被迫包含时间列，跨月重复投票无法在约束层拦截，语义被破坏，故不采用。

**event_report（原始上报审计表）**：每次上报 API 的原始载荷与判重裁决结果，用于上报溯源、挖掘证据留存与反作弊统计：

```sql
CREATE TABLE evt.event_report (
    id              bigserial   NOT NULL PRIMARY KEY,
    payload         jsonb       NOT NULL,              -- 原始上报载荷
    result          text        NOT NULL,              -- NEW / MERGED / DUPLICATE
    target_event_id bigint,                            -- 裁决指向的事件
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ON evt.event_report (target_event_id, created_at);
```

**event_type（类型字典表）**：运营配置驱动，新增事件类型零代码变更：

```sql
CREATE TABLE evt.event_type (
    code        text     PRIMARY KEY,                  -- JAM / ACCIDENT / ...
    name        text     NOT NULL,
    default_ttl interval NOT NULL,                     -- 默认存活时间
    severity    smallint NOT NULL                      -- 透出优先级
);
```

**outbox（事件变更表）**：事件写入与状态变更同事务记录（kind：CREATED / MERGED / VERDICT / EXPIRED / RESOLVED），Worker 消费。1.0 原型为独立表 + 进程内消费循环（日志模拟广播与挖掘回流），生产替换为 PGMQ Worker：

```sql
CREATE TABLE evt.outbox (
    id           bigserial   NOT NULL PRIMARY KEY,
    event_id     bigint      NOT NULL,
    kind         text        NOT NULL,
    payload      jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
CREATE INDEX ON evt.outbox (id) WHERE processed_at IS NULL;
```

### 4.3 定时任务与后台循环

| 频率 | 任务 | 原型实现 | 生产实现 |
| ---- | ---- | ---- | ---- |
| 每分钟 | TTL 扫描 | 进程内后台循环（BackgroundTasks，30s） | pg_cron |
| 每 2 秒 | outbox 消费 | 进程内后台循环（日志模拟） | PGMQ Worker |
| 每 10 分钟 | score 衰减重算 | 未启用（查询时惰性计算待选） | pg_cron |
| 每天 | 终态归档 | 未启用 | 分区裁剪 / Parquet 导出 |

> TTL 扫描与 outbox 消费是内部定时任务，**不提供 HTTP 端点**；原型中
> BackgroundTasks 组件（infrastructure/background.py）封装启动与优雅停止，
> 两个注入参数（扫描用例、drain 函数）即生产替换点。

### 4.4 容量评估

城市级活跃事件量级 O(10^4)，日上报与众验写入量级 O(10^5–10^6)。所有热路径查询（判重、召回、瓦片、待验证过滤）均命中 `status = ACTIVE` 部分索引，实际扫描集与活跃集同量级；单实例支撑无压力。增长路径为分区裁剪 + 归档 + 独立集群拆分，无需提前引入分库中间件或外部缓存。

---

## 5 数据整体流向

### 5.1 总体数据流

见 1.4 总体架构。五条链路：上报（含判重合并）、众验裁决、挖掘接入与回流、TTL 失效、瓦片透出。所有状态变更经 outbox → PGMQ 异步化，实时通知经 LISTEN/NOTIFY 唤醒 WebSocket Gateway 按区域订阅推送。

### 5.2 上报链路

1. 客户端或挖掘服务提交 `POST /v1/events`。
2. Event Service 执行判重查询：H3 res 9 k-ring + 同类型 + 时间窗（线性事件按 road_segment_id）。
3. 命中既有事件：并入——report_count + 1、计分叠加、TTL 刷新，返回 event_id（merged = true）；未命中：新建事件，expire_at = occurred_at + default_ttl（TTL 从观察时刻起算），返回 merged = false。
4. 同一事务写 outbox（原型：进程内 drain 循环消费；生产：PGMQ Worker 投递）。
5. LISTEN/NOTIFY 唤醒 WebSocket Gateway，向区域订阅用户广播新事件（设计保留；1.0 原型未含 WS 网关）。

### 5.3 众验链路

1. 透出：路线召回（主形态直连与可选周边，`needs_verification` 标记随透出携带）。
2. 客户端渲染验证卡片，提交 `POST /v1/events/{id}/verdicts`（CONFIRM / DENY + 当前位置）。
3. Event Service 事务内写 event_verdict 并更新 score / expire_at / status：CONFIRM 触发续期；DENY 达关闭阈值置 REJECTED。
4. 同一事务写 outbox（消费路径同 5.2）。
5. LISTEN/NOTIFY 唤醒 WebSocket Gateway，区域订阅用户收到事件状态更新或下线通知（设计保留；1.0 原型未含 WS 网关）。

### 5.4 挖掘事件链路

挖掘服务产出启发式事件后调用统一上报接口（source = MINED + evidence），进入与用户上报完全相同的判重、计分、裁决链路。回流方向：事件到达终态（EXPIRED / REJECTED / RESOLVED）后，Worker 将终态结论与期间累计的众验票数作为标注数据投回 PGMQ 供挖掘服务消费，形成"挖掘 → 众验 → 反哺模型"的闭环。

### 5.5 瓦片链路

上层瓦片服务按 viewport 请求 `GET /v1/tiles/{z}/{x}/{y}`（JSON 数据源），事件服务按 3.5 的 LOD 规则执行聚合或明细查询：聚合分支为 ACTIVE 部分索引 + 库内 `h3_cell_to_parent` 父桶归并，明细分支为 GIST 部分索引 + 瓦片包围盒相交。上层叠加渲染后向终端分发；生产环境低层级瓦片物化或 CDN 缓存后，瓦片链路与在线库解耦（见 benchmark-report.md）。

### 5.6 失效与归档链路

到期扫描（原型每 30 秒，生产 pg_cron 每分钟）将到期 ACTIVE 事件置 EXPIRED 并写 outbox；WebSocket Gateway 收到下线通知后向区域订阅用户推送事件移除（设计保留）；终态事件按天归档，供审计与挖掘回流消费。

---

## 6 与 MobilityOS 的集成边界

| 组件 | 复用方式 | 本系统新增 |
| ---- | ---- | ---- |
| PG-GEO 集群 | 事件库独立 schema（PostGIS + H3） | event / verdict / report / type / outbox 五张表 |
| OSR 路网 | 路线规划结果的 segment_id 与几何用于走廊召回 | 无 |
| 上层瓦片服务 | 消费本系统 JSON 瓦片接口叠加渲染（或复用同条 SQL 语义实现 MVT 函数图层） | 无 |
| WebSocket Gateway | 复用区域订阅与推送通道 | 事件变更通知 topic |
| PGMQ / pg_cron / LISTEN-NOTIFY | 异步、定时、通知三件套直接复用 | 无 |

基础设施新增为零。

## 7 扩展性说明

类型与参数全部配置化（event_type 字典 + 裁决参数表），新增事件类型、调整 TTL 与阈值为运营操作。多城市部署按城市分区或独立 schema 平移。规模化的三个自然拆分点：瓦片聚合物化（查询代价上升时引入物化聚合表）、事件库独立集群（PG-GEO 负载互相影响时）、众验链路事件外投（真实吞吐需要多消费者与重放时，届时再评估 Kafka 类组件，当前阶段不引入）。

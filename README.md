# Traffic Event Platform 1.0 原型

交通事件上报与众验系统（设计文档：`~/Desktop/TrafficEventPlatform.md`）的可运行实现。

**入口**：[设计之书](docs/book.html)（八章叙事版设计推理，含瓦片层级系统与 H3 原理两章）·
[落地页](docs/index.html)（一页浓缩，浏览器直接打开；GitHub Pages 部署根页）

技术栈：Python 3.14（uv 管理）· FastAPI · PostgreSQL 17 + PostGIS + h3-pg · psycopg3 · h3-py

## 架构（Clean Architecture + DDD）

```
src/event_platform/
├── domain/            领域层（纯 Python，零依赖）
│   ├── event.py       Event 聚合根：状态机、TTL 续期、裁决阈值
│   ├── verdict.py     Verdict 值对象、MergePolicy 判重策略
│   ├── scoring.py     距离权重、球面距离（纯函数）
│   ├── ports.py       Protocol 端口：Repository / H3 / Clock / TypeCatalog
│   └── exceptions.py  领域异常
├── application/       应用层（用例编排，只依赖 domain）
│   ├── report_event.py     上报：判重查询 → 命中并入 / 新建
│   ├── submit_verdict.py   众验：距离权重 → 聚合裁决 → 事务保存（幂等）
│   ├── query_events.py     路线召回（segment 直连 + 可选 H3 走廊两级过滤）
│   └── ttl_sweep.py        TTL 扫描
├── infrastructure/    基础设施层（实现 domain 端口）
│   ├── pg_repositories.py  PG 仓储（事务边界收敛于此）
│   ├── h3_provider.py      h3-py 实现
│   └── db.py               连接池、Clock 实现
└── api/               接口层（FastAPI）
    ├── deps.py        组合根：Protocol ↔ 实现接线
    ├── main.py        lifespan + 后台任务（TTL 扫描 / outbox 消费）
    └── routes/        events / verdicts 路由
```

依赖方向：api → application → domain ← infrastructure（依赖倒转）。
测试通过注入 FixedClock / 内存对象隔离领域逻辑；集成测试连本机 PG。

## 初始化

```bash
# 数据库（本机 PG17，需已装 PostGIS 与 h3 扩展——见建库说明）
psql -d postgres -c "CREATE DATABASE eventplatform;"
psql -d postgres -c "CREATE DATABASE eventplatform_test;"
psql -d eventplatform_test -c "CREATE EXTENSION IF NOT EXISTS postgis;"
psql -d eventplatform -c "CREATE EXTENSION IF NOT EXISTS postgis;"

# 依赖
uv sync

# DDL（幂等）
psql -d eventplatform -f migrations/001_init.sql
psql -d eventplatform_test -f migrations/001_init.sql
```

> 注：判重与召回的 H3 计算在应用侧（h3-py），SQL 按 bigint 列过滤；
> 瓦片聚合分支的 `h3_cell_to_parent` 在库内执行，需要目标库启用 h3 扩展
> （`CREATE EXTENSION h3`，本机已就绪）。

## 运行

```bash
uv run uvicorn event_platform.api.main:app --port 8300
# 文档：http://localhost:8300/docs
```

## 接口（对齐设计文档第 3 章）

| 方法 | 路径 | 用途 |
| ---- | ---- | ---- |
| POST | `/v1/events` | 上报（判重合并：H3 k-ring + 类型 + 时间窗） |
| GET | `/v1/events/{id}` | 事件详情 |
| POST | `/v1/events/{id}/verdicts` | 众验提交（CONFIRM 续期 / DENY 阈值关闭，幂等） |
| POST | `/v1/events/{id}/withdraw` | 上报者撤回 |
| POST | `/v1/route/events` | 路线召回：主形态 segment 直连；可选周边走廊（corridor_m > 0 且提供几何，可降级）。响应为 GeoJSON Point FeatureCollection |
| GET | `/v1/tiles/{z}/{x}/{y}` | 瓦片协议查询：z ≤ 12 返回 H3 桶聚合（Polygon 六边形边界 + 计数）、z ≥ 13 返回事件明细（Point）——GeoJSON FeatureCollection，供上层瓦片服务叠加渲染 |

与文档的已知差异：路线召回因 polyline 载荷长度由 GET 调整为 POST；
TTL 扫描与 outbox 消费以后台任务替代 pg_cron / PGMQ Worker（生产环境替换）；
TTL 扫描为内部定时任务，不提供 HTTP 端点。

## 测试

```bash
uv run pytest              # 领域单测 + API 集成（连 eventplatform_test）
uv run pyright             # 严格类型检查
```

## 接口契约

`docs/openapi.json` 是本服务的正式 OpenAPI 3.1 契约（代码生成、随仓库版本化）。
接口变更后重新导出并提交：

```bash
uv run python -m event_platform.api.export_openapi
```

消费方（上层瓦片服务等）可基于该契约生成客户端（openapi-generator / openapi-typescript）；
配合 openapi-diff 可在 CI 中检测破坏性变更。

## 示例

```bash
# 上报一起事故
curl -s localhost:8300/v1/events -H 'content-type: application/json' \
  -d '{"type_code":"ACCIDENT","lng":116.457,"lat":39.908,"uid":100}'

# 附近用户确认（透出即众验）
curl -s localhost:8300/v1/events/1/verdicts -H 'content-type: application/json' \
  -d '{"uid":200,"verdict":"CONFIRM","lng":116.457,"lat":39.908}'

# 路线走廊召回
curl -s localhost:8300/v1/route/events -H 'content-type: application/json' \
  -d '{"route":[[116.44,39.90],[116.48,39.91]],"corridor_m":600}'
```

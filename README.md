# event-platform · 交通事件上报与核实

从一条拥堵报告出发，按位置和时间合并重复上报，记录途经用户的反馈，再把仍然有效的路况交给导航和地图。

[交通事件存储与空间查询](https://dontreadthisline.github.io/event-platform/) · [数据流与事务](https://dontreadthisline.github.io/event-platform/04-architecture.html) · [路线查询](https://dontreadthisline.github.io/event-platform/05-funnels.html) · [接口契约](docs/openapi.json)

一条 `JAM` 上报在 08:00 到达，默认有效到 08:30。另一位司机在 08:04 报告同一处拥堵，若命中判重条件，系统沿用原编号，把到期时间推到 08:34。到了 08:34，路线查询会滤掉它。即使后台还没把状态改成 `EXPIRED`，司机也看不到这条提醒了。

## 代码从哪里读

- 写入从 `api/routes/events.py` 进入 `application/report_event.py`。上报位置的一圈 H3 邻格、类型和前后十分钟共同决定候选。选择最新创建的一条，可能把不同方向的两起事件合并。
- `domain/event.py` 保存计分和状态规则。一次合并、一次投票、一次撤回各自改变哪些字段，见[逐分钟示例](https://dontreadthisline.github.io/event-platform/01-lifecycle.html)。
- `infrastructure/pg_repositories.py` 在同一写事务中更新业务记录和 outbox。查候选与写入之间仍可能出现并发竞争。后台扫描和消息处理由 `api/main.py` 启动。
- 读取分为路线和瓦片。前者用路段编号和可选的 PostGIS 走廊，后者按缩放级别返回 H3 聚合区域或事件点。两者均检查状态和到期时间。

目录均相对于 `src/event_platform/`。开发环境使用 Python 3.14、uv、PostgreSQL 17、PostGIS 和 h3-pg。

## 首次初始化

下面在本机 PostgreSQL 上新建演示库，要求当前角色能建库、启用扩展，服务器已安装 PostGIS 和 h3-pg。若库名已占用，请改用新名称，并同步修改连接地址。

```bash
uv sync &&
createdb -h localhost -p 5432 eventplatform_demo &&
psql -X -v ON_ERROR_STOP=1 -h localhost -p 5432 -d eventplatform_demo \
  -c 'CREATE EXTENSION postgis' -c 'CREATE EXTENSION h3' -f migrations/001_init.sql &&
EVT_DATABASE_URL=postgresql://localhost:5432/eventplatform_demo \
  uv run uvicorn event_platform.api.main:app --port 8300
```

未设置 `EVT_DATABASE_URL` 时，默认库名为 `eventplatform`。示例显式指定 `eventplatform_demo`。启动日志会打印连接地址，请避免在地址里写入密码。接口文档位于 `http://localhost:8300/docs`。

## 用三次请求核对结果

保持服务运行，另开终端执行。先保存新事件编号，第二位用户在原地确认，最后查找路段 `east-17`。

```bash
base=http://localhost:8300
response=$(curl -fsS "$base/v1/events" -H 'Content-Type: application/json' \
  -d '{"type_code":"JAM","lng":116.457,"lat":39.908,"uid":100,"road_segment_id":"east-17"}')
id=$(printf '%s' "$response" | python3 -c 'import json,sys;print(json.load(sys.stdin)["event_id"])')
curl -fsS "$base/v1/events/$id/verdicts" -H 'Content-Type: application/json' \
  -d '{"uid":200,"verdict":"CONFIRM","lng":116.457,"lat":39.908}'
curl -fsS "$base/v1/route/events" -H 'Content-Type: application/json' \
  -d '{"segment_ids":["east-17"],"route":[[116.44,39.90],[116.48,39.91]],"corridor_m":600}'
```

在空库里，初次上报得 0.5 分，确认后为 1.5 分。路线响应中 `features[0].properties` 应含同一 `event_id`、`on_route=true` 和 `distance_m=0`。这是按编号匹配的结果。[第十章](https://dontreadthisline.github.io/event-platform/08-api.html)还演示了重复投票时的响应。

## 测试

只测计分、续期和状态迁移，无需数据库。

```bash
uv run pytest --noconftest -q tests/test_domain.py
uv run pyright
```

**集成测试会删除并重建 `evt` 模式，并在用例之间清空业务表。** [测试装配](tests/conftest.py)固定连接本机 5432 端口的 `eventplatform_test`，`EVT_DATABASE_URL` 不会改变它。仅在专用测试实例上首次建库后运行全套测试。后续运行前也要确认库中没有需保留的数据。

```bash
createdb -h localhost -p 5432 eventplatform_test &&
psql -X -v ON_ERROR_STOP=1 -h localhost -p 5432 -d eventplatform_test \
  -c 'CREATE EXTENSION postgis' -c 'CREATE EXTENSION h3' &&
uv run pytest
```

接口发生变化后用 `uv run python -m event_platform.api.export_openapi` 更新契约。书稿位于 [docs-book](docs-book)。安装 Quarto 后执行 `./scripts/publish-docs.sh`，生成 Pages 使用的 `docs/`，并检查站内路径和搜索锚点。

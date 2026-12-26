# event-platform · 交通事件上报与核实

从一条拥堵报告出发，按位置和时间合并重复上报，记录途经用户的反馈，再把仍然有效的路况交给导航和地图。

[设计之书](https://dontreadthisline.github.io/event-platform/) · [数据流与事务](docs-book/04-architecture.qmd) · [路线查询](docs-book/05-funnels.qmd) · [接口契约](docs/openapi.json)

## 代码从哪里读

- 写入从 `api/routes/events.py` 进入 `application/report_event.py`。上报位置的一圈 H3 邻格、类型和前后十分钟共同决定候选。选择最新创建的一条，可能把不同方向的两起事件合并。
- `domain/event.py` 保存计分和状态规则。一次合并、一次投票、一次撤回各自改变哪些字段，见[逐分钟示例](docs-book/01-lifecycle.qmd)。
- `infrastructure/pg_repositories.py` 在同一写事务中更新业务记录和 outbox。查候选与写入之间仍可能出现并发竞争。后台扫描和消息处理由 `api/main.py` 启动。
- 读取分为路线和瓦片。前者用路段编号和可选的 PostGIS 走廊，后者按缩放级别返回 H3 聚合区域或事件点。两者均检查状态和到期时间。

目录均相对于 `src/event_platform/`。开发环境使用 Python 3.14、uv、PostgreSQL 17、PostGIS 和 h3-pg。

## 首次初始化

以下命令只用于新建的空库。确保服务器已安装扩展文件。

```bash
uv sync
for db in eventplatform eventplatform_test; do
  createdb "$db" || exit 1
  psql -v ON_ERROR_STOP=1 -d "$db" -c 'CREATE EXTENSION postgis' -c 'CREATE EXTENSION h3' -f migrations/001_init.sql || exit 1
done
uv run uvicorn event_platform.api.main:app --port 8300
```

用 `EVT_DATABASE_URL` 指定连接地址。接口文档位于 `http://localhost:8300/docs`。

## 用三次请求核对结果

```bash
base=http://127.0.0.1:8300
response=$(curl -fsS "$base/v1/events" -H 'Content-Type: application/json' \
  -d '{"type_code":"JAM","lng":116.457,"lat":39.908,"uid":100,"road_segment_id":"east-17"}')
id=$(printf '%s' "$response" | python3 -c 'import json,sys;print(json.load(sys.stdin)["event_id"])')
curl -fsS "$base/v1/events/$id/verdicts" -H 'Content-Type: application/json' \
  -d '{"uid":200,"verdict":"CONFIRM","lng":116.457,"lat":39.908}'
curl -fsS "$base/v1/route/events" -H 'Content-Type: application/json' \
  -d '{"segment_ids":["east-17"],"route":[[116.44,39.90],[116.48,39.91]],"corridor_m":600}'
```

## 测试

```bash
uv run pytest              # 领域单测 + API 集成（连 eventplatform_test）
uv run pyright             # 严格类型检查
```

接口发生变化后用 `uv run python -m event_platform.api.export_openapi` 更新契约。书稿位于 docs-book，执行 `./scripts/publish-docs.sh` 生成 Pages 使用的 docs 目录。

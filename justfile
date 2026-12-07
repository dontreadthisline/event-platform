# Traffic Event Platform 任务入口
# 用法: just ui / just ui-stop / just docs / just serve / just stop

default: docs

# 一键启动前后端（API + React 前端）
ui:
    ./scripts/start-frontend.sh

# 停止前后端
ui-stop:
    ./scripts/start-frontend.sh stop

# 构建书并同步到 docs/ (quarto render + 产物验证 + 根部署后处理 + 死链检查)
docs:
    ./scripts/publish-docs.sh

# 固定端口后台预览落地页+书 (先构建再预览, 幂等)
# 入口: http://localhost:4868/docs-book/landing.html
serve: docs
    @lsof -tiTCP:4868 -sTCP:LISTEN | xargs kill 2>/dev/null || true
    (python3 -m http.server 4868 --bind 127.0.0.1 > /dev/null 2>&1 &)
    sleep 1
    @echo "落地页: http://localhost:4868/docs-book/landing.html"
    @echo "书:     http://localhost:4868/docs-book/book/index.html"

# 改 qmd 自动重渲染的交互式预览 (quarto 原生, 独立端口)
watch:
    cd docs-book && quarto preview --port 4869

# 停止书预览
stop:
    lsof -tiTCP:4868 -sTCP:LISTEN | xargs kill 2>/dev/null || echo "无运行实例"

# 跑测试
test:
    uv run pytest tests/ -q

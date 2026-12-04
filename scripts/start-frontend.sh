#!/usr/bin/env bash
# start-frontend.sh — 一键启动前后端（事件 API + React 前端）
# 用法: ./scripts/start-frontend.sh [stop]
set -euo pipefail
cd "$(dirname "$0")/.."

API_PORT=8300
FRONTEND_PORT=5173

if [ "${1:-}" = "stop" ]; then
  echo "停止前后端..."
  lsof -tiTCP:$API_PORT -sTCP:LISTEN | xargs kill 2>/dev/null || true
  lsof -tiTCP:$FRONTEND_PORT -sTCP:LISTEN | xargs kill 2>/dev/null || true
  echo "已停止"
  exit 0
fi

# ---- 后端：事件 API（uv + uvicorn） ----
if lsof -tiTCP:$API_PORT -sTCP:LISTEN > /dev/null 2>&1; then
  echo "API 已在运行 (:$API_PORT)"
else
  echo "启动事件 API (:$API_PORT)..."
  EVT_DATABASE_URL=postgresql://localhost:5432/eventplatform_bench \
    nohup uv run uvicorn event_platform.api.main:app \
    --port $API_PORT --log-level warning > /tmp/evt-api.log 2>&1 &
  for i in $(seq 1 30); do
    curl -s -o /dev/null "localhost:$API_PORT/healthz" && break
    sleep 0.5
  done
  echo "API 就绪 (:$API_PORT)"
fi

# ---- 前端：React + Vite dev server（npm） ----
if lsof -tiTCP:$FRONTEND_PORT -sTCP:LISTEN > /dev/null 2>&1; then
  echo "前端已在运行 (:$FRONTEND_PORT)"
else
  echo "启动前端 dev server (:$FRONTEND_PORT)..."
  cd frontend
  if [ ! -d node_modules ]; then
    echo "首次运行，安装依赖..."
    npm install --no-audit --no-fund
  fi
  nohup npx vite --port $FRONTEND_PORT > /tmp/vite-dev.log 2>&1 &
  cd ..
  for i in $(seq 1 30); do
    curl -s -o /dev/null "localhost:$FRONTEND_PORT/" && break
    sleep 0.5
  done
  echo "前端就绪 (:$FRONTEND_PORT)"
fi

echo ""
echo "  前端:  http://localhost:$FRONTEND_PORT"
echo "  API:   http://localhost:$API_PORT"
echo "  停止:  ./scripts/start-frontend.sh stop"

open "http://localhost:$FRONTEND_PORT"

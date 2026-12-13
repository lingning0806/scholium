#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-$HOME/.cache/scholium/venv}"

if [[ -f "$ROOT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT_DIR/.env"
  set +a
fi

if [[ "${1:-}" == "--gemini" ]]; then
  read -r -s -p "Gemini API Key（仅本次运行）: " GEMINI_API_KEY
  printf '\n'
  [[ "$GEMINI_API_KEY" =~ [^[:space:]] ]] || { echo "未输入密钥，启动已取消。" >&2; exit 1; }
  export GEMINI_API_KEY
fi

BACKEND_PORT="${SCHOLIUM_PORT:-8420}"
export SCHOLIUM_PORT="$BACKEND_PORT"
FRONTEND_PORT="${SCHOLIUM_FRONTEND_PORT:-5178}"

if [[ ! "$BACKEND_PORT" =~ ^[0-9]{1,5}$ || ! "$FRONTEND_PORT" =~ ^[0-9]{1,5}$ ]] ||
   (( 10#$BACKEND_PORT < 1 || 10#$BACKEND_PORT > 65535 || 10#$FRONTEND_PORT < 1 ||
      10#$FRONTEND_PORT > 65535 || 10#$BACKEND_PORT == 10#$FRONTEND_PORT )); then
  echo "前后端需使用两个不同的有效端口。" >&2
  exit 1
fi
if curl -s --noproxy '*' --max-time 1 "http://127.0.0.1:$BACKEND_PORT/api/v1/system/health" >/dev/null; then
  echo "后端端口已被占用，请先关闭已有服务，或指定其他端口。" >&2
  exit 1
fi

echo "▶ 启动 Scholium（星注）后端 FastAPI (http://127.0.0.1:${BACKEND_PORT})..."
(
  cd "$ROOT_DIR/backend"
  exec uv run --frozen uvicorn app.main:app --host "${SCHOLIUM_HOST:-127.0.0.1}" --port "$BACKEND_PORT"
) &
BACKEND_PID=$!
unset GEMINI_API_KEY OPENAI_API_KEY DEEPSEEK_API_KEY
FRONTEND_PID=""

cleanup() {
  echo ""
  echo "▶ 正在停止 Scholium 服务..."
  if [[ -n "$FRONTEND_PID" ]]; then kill "$FRONTEND_PID" 2>/dev/null || true; fi
  kill "$BACKEND_PID" 2>/dev/null || true
  wait "$BACKEND_PID" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# Avoid opening a reader pointing at a stale service when the chosen port is busy.
for attempt in {1..300}; do
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    echo "后端已退出，请检查端口、依赖及书库权限。" >&2
    exit 1
  fi
  if curl -fs --noproxy '*' --max-time 1 "http://127.0.0.1:$BACKEND_PORT/api/v1/system/health" >/dev/null; then
    break
  fi
  if [[ "$attempt" == 300 ]]; then echo "等待后端启动超时。" >&2; exit 1; fi
  sleep 0.2
done

echo "▶ 启动 Scholium 前端 Vite (http://127.0.0.1:${FRONTEND_PORT})..."
cd "$ROOT_DIR/frontend"
./node_modules/.bin/vite --strictPort --port "$FRONTEND_PORT" --host 127.0.0.1 &
FRONTEND_PID=$!
while kill -0 "$FRONTEND_PID" 2>/dev/null; do
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then echo "后端意外停止。" >&2; exit 1; fi
  sleep 0.5
done
wait "$FRONTEND_PID"

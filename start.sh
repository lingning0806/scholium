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
  [[ -n "$GEMINI_API_KEY" ]] || { echo "未输入密钥，启动已取消。" >&2; exit 1; }
  export GEMINI_API_KEY
fi

BACKEND_PORT="${SCHOLIUM_PORT:-8420}"
FRONTEND_PORT="${SCHOLIUM_FRONTEND_PORT:-5178}"

echo "▶ 启动 Scholium（星注）后端 FastAPI (http://127.0.0.1:${BACKEND_PORT})..."
(
  cd "$ROOT_DIR/backend"
  exec uv run uvicorn app.main:app --host "${SCHOLIUM_HOST:-127.0.0.1}" --port "$BACKEND_PORT"
) &
BACKEND_PID=$!
unset GEMINI_API_KEY

cleanup() {
  echo ""
  echo "▶ 正在停止 Scholium 服务..."
  kill "$BACKEND_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "▶ 启动 Scholium 前端 Vite (http://127.0.0.1:${FRONTEND_PORT})..."
cd "$ROOT_DIR/frontend"
./node_modules/.bin/vite --port "$FRONTEND_PORT" --host 127.0.0.1

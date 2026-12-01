#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="$HOME/.local/bin:$PATH"

RUN_DIR="$ROOT/data/run"
LOG_DIR="$ROOT/data/logs"

API_HOST="${API_HOST:-127.0.0.1}"
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-5173}"
DB_PORT="${DB_PORT:-5433}"
AUDIO_PORT="${AUDIO_PORT:-8880}"
COMFYUI_PORT="${COMFYUI_PORT:-8188}"
STUDIO_RUNTIMES="${STUDIO_RUNTIMES:-$HOME/studio-runtimes}"

RELOAD=0
START_DB=1
START_FRONTEND=1
START_RUNTIMES=1

usage() {
  cat <<'EOF'
Usage: ./start.sh [options]

Starts Studio services: PostgreSQL (Docker), Alembic migrations, FastAPI API,
background job worker, Vite frontend, and any installed local AI runtimes.

Options:
  --reload        Enable uvicorn auto-reload for backend development
  --no-db         Skip starting Docker PostgreSQL (use an already-running DB)
  --no-frontend   Skip starting the Vite frontend dev server
  --no-runtimes   Skip starting optional local runtimes (audio_server, ComfyUI)
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --reload) RELOAD=1 ;;
    --no-db) START_DB=0 ;;
    --no-frontend) START_FRONTEND=0 ;;
    --no-runtimes) START_RUNTIMES=0 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

mkdir -p "$RUN_DIR" "$LOG_DIR"

compose_cmd() {
  if docker compose version >/dev/null 2>&1; then
    echo "docker compose"
  elif command -v docker-compose >/dev/null 2>&1; then
    echo "docker-compose"
  else
    return 1
  fi
}

port_open() {
  local host="$1" port="$2"
  python3 - "$host" "$port" <<'PY' 2>/dev/null
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
for family in (socket.AF_INET, socket.AF_INET6):
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            addr = ("::1" if family == socket.AF_INET6 and host in ("localhost", "127.0.0.1") else host, port)
            if s.connect_ex(addr) == 0:
                sys.exit(0)
    except OSError:
        pass
sys.exit(1)
PY
}

pid_alive() {
  local pidfile="$1"
  [[ -f "$pidfile" ]] || return 1
  local pid
  pid="$(cat "$pidfile" 2>/dev/null || true)"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

wait_for_http() {
  local url="$1" timeout_s="$2" pidfile="$3" logfile="$4" name="$5"
  local elapsed=0
  while (( elapsed < timeout_s * 5 )); do
    if ! pid_alive "$pidfile"; then
      echo "[fail] $name exited unexpectedly. Last log lines ($logfile):" >&2
      tail -n 30 "$logfile" >&2 || true
      return 1
    fi
    if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.2
    elapsed=$((elapsed + 1))
  done
  echo "[fail] $name did not become ready at $url within ${timeout_s}s. Last log lines ($logfile):" >&2
  tail -n 30 "$logfile" >&2 || true
  return 1
}

wait_for_port() {
  local host="$1" port="$2" timeout_s="$3" pidfile="$4" logfile="$5" name="$6"
  local elapsed=0
  while (( elapsed < timeout_s * 5 )); do
    if ! pid_alive "$pidfile"; then
      echo "[fail] $name exited unexpectedly. Last log lines ($logfile):" >&2
      tail -n 30 "$logfile" >&2 || true
      return 1
    fi
    if port_open "$host" "$port"; then
      return 0
    fi
    sleep 0.2
    elapsed=$((elapsed + 1))
  done
  echo "[fail] $name did not open port $port within ${timeout_s}s. Last log lines ($logfile):" >&2
  tail -n 30 "$logfile" >&2 || true
  return 1
}

# 1. Ensure .env exists
if [[ ! -f "$ROOT/.env" ]] && [[ -f "$ROOT/.env.example" ]]; then
  cp "$ROOT/.env.example" "$ROOT/.env"
  if command -v python3 >/dev/null 2>&1; then
    secret="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
    python3 - "$ROOT/.env" "$secret" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
p.write_text(p.read_text().replace("SECRET_KEY=change-me", f"SECRET_KEY={sys.argv[2]}", 1))
PY
  fi
  echo "[init] Created .env from .env.example with a generated SECRET_KEY"
fi

# 2. PostgreSQL (Docker)
if [[ "$START_DB" -eq 1 ]]; then
  if port_open "127.0.0.1" "$DB_PORT"; then
    echo "[ok]   postgres already listening on port $DB_PORT"
  else
    COMPOSE="$(compose_cmd || true)"
    if [[ -z "$COMPOSE" ]]; then
      echo "[fail] Neither 'docker compose' nor 'docker-compose' was found, and port $DB_PORT is not listening." >&2
      exit 1
    fi
    echo "[start] postgres via $COMPOSE..."
    (cd "$ROOT" && $COMPOSE up -d postgres)
    elapsed=0
    while (( elapsed < 60 )); do
      if port_open "127.0.0.1" "$DB_PORT"; then
        break
      fi
      sleep 0.5
      elapsed=$((elapsed + 1))
    done
    if ! port_open "127.0.0.1" "$DB_PORT"; then
      echo "[fail] PostgreSQL did not listen on port $DB_PORT within 30s." >&2
      exit 1
    fi
    echo "[ok]   postgres listening on port $DB_PORT"
  fi
fi

# 3. Backend dependencies & migrations
if [[ ! -x "$ROOT/backend/.venv/bin/python" ]]; then
  echo "[init] Syncing backend environment (uv sync)..."
  (cd "$ROOT/backend" && uv sync)
fi

echo "[init] Running database migrations..."
(cd "$ROOT/backend" && "$ROOT/backend/.venv/bin/alembic" upgrade head)

# 4. Frontend dependencies
if [[ "$START_FRONTEND" -eq 1 ]] && [[ ! -x "$ROOT/frontend/node_modules/.bin/vite" ]]; then
  echo "[init] Installing frontend dependencies (pnpm install)..."
  pnpm --dir "$ROOT/frontend" install
fi

# 5. Start API
API_PIDFILE="$RUN_DIR/api.pid"
API_LOG="$LOG_DIR/api.log"
if pid_alive "$API_PIDFILE"; then
  echo "[skip] api already running (pid $(cat "$API_PIDFILE"))"
elif port_open "$API_HOST" "$API_PORT"; then
  echo "[fail] Port $API_PORT is already in use by another process. Stop it or run ./stop.sh first." >&2
  exit 1
else
  api_args=(app.main:app --host "$API_HOST" --port "$API_PORT")
  if [[ "$RELOAD" -eq 1 ]]; then
    api_args+=(--reload)
  fi
  echo "[start] api (http://$API_HOST:$API_PORT)..."
  (
    cd "$ROOT/backend"
    nohup "$ROOT/backend/.venv/bin/uvicorn" "${api_args[@]}" >"$API_LOG" 2>&1 </dev/null &
    echo $! >"$API_PIDFILE"
  )
  wait_for_http "http://$API_HOST:$API_PORT/api/health" 25 "$API_PIDFILE" "$API_LOG" "api"
  echo "[ok]   api running (pid $(cat "$API_PIDFILE"))"
fi

# 6. Start Worker
WORKER_PIDFILE="$RUN_DIR/worker.pid"
WORKER_LOG="$LOG_DIR/worker.log"
if pid_alive "$WORKER_PIDFILE"; then
  echo "[skip] worker already running (pid $(cat "$WORKER_PIDFILE"))"
else
  echo "[start] worker..."
  (
    cd "$ROOT/backend"
    nohup "$ROOT/backend/.venv/bin/python" -m app.jobs.worker >"$WORKER_LOG" 2>&1 </dev/null &
    echo $! >"$WORKER_PIDFILE"
  )
  sleep 1
  if ! pid_alive "$WORKER_PIDFILE"; then
    echo "[fail] worker exited unexpectedly. Last log lines ($WORKER_LOG):" >&2
    tail -n 30 "$WORKER_LOG" >&2 || true
    exit 1
  fi
  echo "[ok]   worker running (pid $(cat "$WORKER_PIDFILE"))"
fi

# 7. Start Frontend
if [[ "$START_FRONTEND" -eq 1 ]]; then
  WEB_PIDFILE="$RUN_DIR/web.pid"
  WEB_LOG="$LOG_DIR/web.log"
  if pid_alive "$WEB_PIDFILE"; then
    echo "[skip] web already running (pid $(cat "$WEB_PIDFILE"))"
  elif port_open "127.0.0.1" "$WEB_PORT"; then
    echo "[fail] Port $WEB_PORT is already in use by another process. Stop it or run ./stop.sh first." >&2
    exit 1
  else
    echo "[start] web (http://localhost:$WEB_PORT)..."
    (
      cd "$ROOT/frontend"
      nohup "$ROOT/frontend/node_modules/.bin/vite" --port "$WEB_PORT" >"$WEB_LOG" 2>&1 </dev/null &
      echo $! >"$WEB_PIDFILE"
    )
    wait_for_port "127.0.0.1" "$WEB_PORT" 20 "$WEB_PIDFILE" "$WEB_LOG" "web"
    echo "[ok]   web running (pid $(cat "$WEB_PIDFILE"))"
  fi
fi

# 8. Start optional local AI runtimes if installed
if [[ "$START_RUNTIMES" -eq 1 ]]; then
  AUDIO_PY="$STUDIO_RUNTIMES/audio/venv/bin/python"
  AUDIO_SERVER="$ROOT/runtimes/audio_server/server.py"
  if [[ -x "$AUDIO_PY" ]] && [[ -f "$AUDIO_SERVER" ]]; then
    AUDIO_PIDFILE="$RUN_DIR/audio.pid"
    AUDIO_LOG="$LOG_DIR/audio.log"
    if pid_alive "$AUDIO_PIDFILE"; then
      echo "[skip] audio_server already running (pid $(cat "$AUDIO_PIDFILE"))"
    elif port_open "127.0.0.1" "$AUDIO_PORT"; then
      echo "[skip] port $AUDIO_PORT already listening (assuming audio_server is up)"
    else
      echo "[start] audio_server (http://127.0.0.1:$AUDIO_PORT)..."
      (
        cd "$ROOT"
        AUDIO_PORT="$AUDIO_PORT" STUDIO_RUNTIMES="$STUDIO_RUNTIMES" \
          nohup "$AUDIO_PY" "$AUDIO_SERVER" >"$AUDIO_LOG" 2>&1 </dev/null &
        echo $! >"$AUDIO_PIDFILE"
      )
      wait_for_http "http://127.0.0.1:$AUDIO_PORT/health" 20 "$AUDIO_PIDFILE" "$AUDIO_LOG" "audio_server"
      echo "[ok]   audio_server running (pid $(cat "$AUDIO_PIDFILE"))"
    fi
  fi

  COMFY_PY="$STUDIO_RUNTIMES/ComfyUI/venv/bin/python"
  COMFY_MAIN="$STUDIO_RUNTIMES/ComfyUI/main.py"
  if [[ -x "$COMFY_PY" ]] && [[ -f "$COMFY_MAIN" ]]; then
    COMFY_PIDFILE="$RUN_DIR/comfyui.pid"
    COMFY_LOG="$LOG_DIR/comfyui.log"
    if pid_alive "$COMFY_PIDFILE"; then
      echo "[skip] comfyui already running (pid $(cat "$COMFY_PIDFILE"))"
    elif port_open "127.0.0.1" "$COMFYUI_PORT"; then
      echo "[skip] port $COMFYUI_PORT already listening (assuming ComfyUI is up)"
    else
      comfy_args=("$COMFY_MAIN" --listen 127.0.0.1 --port "$COMFYUI_PORT")
      if ! (command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1); then
        comfy_args+=(--cpu)
      fi
      echo "[start] comfyui (http://127.0.0.1:$COMFYUI_PORT)..."
      (
        cd "$STUDIO_RUNTIMES/ComfyUI"
        nohup "$COMFY_PY" "${comfy_args[@]}" >"$COMFY_LOG" 2>&1 </dev/null &
        echo $! >"$COMFY_PIDFILE"
      )
      wait_for_http "http://127.0.0.1:$COMFYUI_PORT/system_stats" 30 "$COMFY_PIDFILE" "$COMFY_LOG" "comfyui"
      echo "[ok]   comfyui running (pid $(cat "$COMFY_PIDFILE"))"
    fi
  fi
fi

echo
echo "Studio is up:"
if [[ "$START_FRONTEND" -eq 1 ]]; then
  echo "  Web UI:   http://localhost:$WEB_PORT"
fi
echo "  API:      http://$API_HOST:$API_PORT (docs: http://$API_HOST:$API_PORT/api/docs)"
echo "  Logs:     $LOG_DIR/"
echo "  Stop:     ./stop.sh"

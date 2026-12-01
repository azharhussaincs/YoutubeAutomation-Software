#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="$ROOT/data/run"
STUDIO_RUNTIMES="${STUDIO_RUNTIMES:-$HOME/studio-runtimes}"

STOP_DB=1
COMPOSE_DOWN=0

usage() {
  cat <<'EOF'
Usage: ./stop.sh [options]

Stops Studio services (frontend, worker, API, optional local runtimes)
and stops the Docker PostgreSQL container.

Options:
  --keep-db   Keep the Docker PostgreSQL container running
  --down      Use 'docker compose down' instead of 'stop' (keeps pgdata volume)
  -h, --help  Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-db) STOP_DB=0 ;;
    --down) COMPOSE_DOWN=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

compose_cmd() {
  if docker compose version >/dev/null 2>&1; then
    echo "docker compose"
  elif command -v docker-compose >/dev/null 2>&1; then
    echo "docker-compose"
  else
    return 1
  fi
}

stop_pid() {
  local pid="$1" name="$2"
  if ! kill -0 "$pid" 2>/dev/null; then
    return 0
  fi

  # Collect direct children (e.g. uvicorn --reload worker) before signaling parent
  local children
  children="$(pgrep -P "$pid" 2>/dev/null || true)"

  kill -TERM "$pid" 2>/dev/null || true
  if [[ -n "$children" ]]; then
    kill -TERM $children 2>/dev/null || true
  fi

  local i=0
  while (( i < 50 )); do
    if ! kill -0 "$pid" 2>/dev/null; then
      break
    fi
    sleep 0.2
    i=$((i + 1))
  done

  if kill -0 "$pid" 2>/dev/null; then
    echo "[warn] $name (pid $pid) did not exit after SIGTERM, sending SIGKILL"
    if [[ -n "$children" ]]; then
      kill -KILL $children 2>/dev/null || true
    fi
    kill -KILL "$pid" 2>/dev/null || true
  fi

  echo "[stop] $name (pid $pid)"
}

stop_by_pidfile() {
  local name="$1"
  local pidfile="$RUN_DIR/$name.pid"
  [[ -f "$pidfile" ]] || return 1
  local pid
  pid="$(cat "$pidfile" 2>/dev/null || true)"
  rm -f "$pidfile"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    stop_pid "$pid" "$name"
    return 0
  fi
  return 1
}

stop_orphans() {
  local name="$1" pattern="$2" expected_cwd="${3:-}"
  local pids p cwd
  pids="$(pgrep -f "$pattern" 2>/dev/null || true)"
  for p in $pids; do
    [[ "$p" == "$$" ]] && continue
    if [[ -n "$expected_cwd" ]]; then
      cwd="$(readlink -f "/proc/$p/cwd" 2>/dev/null || true)"
      [[ "$cwd" == "$expected_cwd" ]] || continue
    fi
    stop_pid "$p" "$name (orphan)"
    stopped_any=1
  done
}

stopped_any=0

for svc in web worker api audio comfyui; do
  if stop_by_pidfile "$svc"; then
    stopped_any=1
  fi
done

# Clean up any orphaned processes belonging specifically to this workspace
stop_orphans "web" "vite/bin/vite\.js" "$ROOT/frontend"
stop_orphans "worker" "app\.jobs\.worker" "$ROOT/backend"
stop_orphans "api" "uvicorn app\.main:app" "$ROOT/backend"
stop_orphans "audio" "$ROOT/runtimes/audio_server/server\.py"
stop_orphans "comfyui" "$STUDIO_RUNTIMES/ComfyUI/main\.py" "$STUDIO_RUNTIMES/ComfyUI"

if [[ "$STOP_DB" -eq 1 ]]; then
  COMPOSE="$(compose_cmd || true)"
  if [[ -n "$COMPOSE" ]]; then
    if docker info >/dev/null 2>&1; then
      if [[ "$COMPOSE_DOWN" -eq 1 ]]; then
        echo "[stop] postgres ($COMPOSE down)..."
        (cd "$ROOT" && $COMPOSE down)
      else
        echo "[stop] postgres ($COMPOSE stop)..."
        (cd "$ROOT" && $COMPOSE stop)
      fi
      stopped_any=1
    else
      echo "[skip] Docker daemon is not reachable; skipping postgres stop"
    fi
  fi
fi

if [[ "$stopped_any" -eq 0 ]]; then
  echo "Studio is not running."
fi

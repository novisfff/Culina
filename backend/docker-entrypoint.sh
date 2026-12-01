#!/bin/sh
set -eu

case "${1:-serve}" in
  migrate)
    exec alembic upgrade head
    ;;
  serve)
    if [ "$#" -gt 0 ]; then
      shift
    fi
    if [ "${CULINA_AUTO_MIGRATE:-true}" = "true" ]; then
      alembic upgrade head
    fi
    if [ "$#" -gt 0 ]; then
      exec "$@"
    fi
    exec uvicorn app.main:app --host 0.0.0.0 --port 8010 --no-access-log
    ;;
  *)
    exec "$@"
    ;;
esac

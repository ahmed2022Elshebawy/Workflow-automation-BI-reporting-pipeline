#!/usr/bin/env sh
# Container startup: wait for DB → migrate → seed (if empty) → run the given command.
set -eu

echo "[entrypoint] waiting for database..."
python -m app.db.wait

echo "[entrypoint] applying migrations..."
alembic upgrade head

case "$(echo "${SEED_ON_STARTUP:-true}" | tr '[:upper:]' '[:lower:]')" in
  true|1|yes)
    echo "[entrypoint] seeding (no-op if tickets already exist)..."
    python -m app.seed
    ;;
  *)
    echo "[entrypoint] SEED_ON_STARTUP disabled, skipping seed"
    ;;
esac

echo "[entrypoint] starting: $*"
exec "$@"

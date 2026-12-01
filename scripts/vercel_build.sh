#!/usr/bin/env bash
# Vercel build step: frontend assets, collected static files, migrations.
#
# Vercel functions have no shell, so anything that must happen exactly once
# (schema migrations, the first admin account) happens here.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "==> Removing stale bytecode"
find . -path ./frontend/node_modules -prune -o -path ./node_modules -prune -o \
  -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find . -path ./frontend/node_modules -prune -o -type f \( -name '*.pyc' -o -name '*.pyo' \) -print -delete >/dev/null 2>&1 || true

echo "==> Building the frontend (Vite + Tailwind)"
npm run build --prefix frontend

echo "==> Collecting static files"
python manage.py collectstatic --noinput

# Vercel serves static assets from the output directory before invoking the
# function, so the collected files are copied under their public prefix.
echo "==> Publishing static files to public/static"
rm -rf public
mkdir -p public
cp -R staticfiles/. public/static/

echo "==> Checking the deployment configuration"
python manage.py check

if [ "${RUN_MIGRATIONS:-1}" != "0" ]; then
  # Neon's pooled endpoint (PgBouncer in transaction mode) cannot run DDL
  # inside a transaction reliably, so migrations prefer the unpooled URL.
  MIGRATION_URL="${DATABASE_URL_UNPOOLED:-${DATABASE_URL:-}}"
  if [ -n "$MIGRATION_URL" ]; then
    echo "==> Applying migrations"
    DATABASE_URL="$MIGRATION_URL" python manage.py migrate --noinput
  else
    echo "==> No DATABASE_URL or DATABASE_URL_UNPOOLED set; skipping migrations"
  fi
fi

echo "==> Bootstrapping the first admin (no-op when the variables are unset)"
python manage.py bootstrap_admin

echo "==> Reporting the media-storage configuration"
python manage.py check_file_storage --config-only || true

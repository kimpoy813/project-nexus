#!/usr/bin/env bash
# Vercel install step: Python runtime + the Vite frontend toolchain.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m pip install --upgrade --quiet pip
python3 -m pip install --quiet -r requirements.txt

# The frontend is built into static/goey during the build step, so its
# devDependencies (Vite, Tailwind) are required here as well.
if [ -f frontend/package-lock.json ]; then
  npm ci --prefix frontend
else
  npm install --prefix frontend
fi

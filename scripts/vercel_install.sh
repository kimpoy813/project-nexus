#!/usr/bin/env bash
# Vercel install step: Python runtime + the Vite frontend toolchain.
set -euo pipefail
cd "$(dirname "$0")/.."

# Vercel's Python is managed by uv and refuses a plain `pip install` (PEP 668:
# "externally-managed-environment"). The build machine is disposable, so install
# into it directly rather than building a virtualenv; the function's runtime
# dependencies are installed by Vercel's Python builder from the same
# requirements.txt.
install_python_requirements() {
  python3 -m pip install --quiet --break-system-packages -r requirements.txt && return 0
  # A uv-managed interpreter may expose uv instead of a writable pip.
  uv pip install --system --quiet -r requirements.txt
}

install_python_requirements

# The frontend is built into static/goey during the build step, so its
# devDependencies (Vite, Tailwind) are required here as well.
if [ -f frontend/package-lock.json ]; then
  npm ci --prefix frontend
else
  npm install --prefix frontend
fi

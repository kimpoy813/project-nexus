"""Vercel Python entry point (WSGI).

Vercel wraps this module's ``app`` as a serverless function. Everything that is
not a static file is rewritten here by ``vercel.json``, so Django handles all
routing exactly as it does under Gunicorn.
"""

import os
import sys
from pathlib import Path

# The function's working directory is the deployment root, but adding it
# explicitly keeps `python api/index.py` and test imports working too.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "conf.settings")

from conf.wsgi import application  # noqa: E402  (after DJANGO_SETTINGS_MODULE is set)

# Vercel's Python runtime looks for `app`; `application` is kept for WSGI
# servers that import this module directly.
app = application

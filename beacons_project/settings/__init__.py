"""
Automatic environment dispatcher for `beacons_project.settings`.
Reads `.env` via django-environ and loads `.prod` or `.dev` based on `DJANGO_ENV`
(defaulting to `.prod` on Vercel serverless deployments or when `DEBUG` is False).
"""

import os
from pathlib import Path

import environ

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
_ENV_FILE = _BASE_DIR / '.env'
if _ENV_FILE.exists():
    environ.Env.read_env(str(_ENV_FILE))

_IS_VERCEL = any(os.environ.get(k, '').strip() for k in ('VERCEL', 'VERCEL_ENV', 'VERCEL_URL'))
_env_mode = os.environ.get('DJANGO_ENV', '').strip().lower()
if _IS_VERCEL:
    # Vercel is always production: a stray DJANGO_ENV=development can never enable debug pages.
    _env_mode = 'production'
if not _env_mode:
    if _IS_VERCEL:
        _env_mode = 'production'
    else:
        _raw_debug = os.environ.get('DEBUG', os.environ.get('DJANGO_DEBUG', 'True')).strip().lower()
        _env_mode = 'production' if _raw_debug in ('false', '0', 'no') else 'development'

if _env_mode in ('prod', 'production'):
    from .prod import *  # noqa: F401, F403
else:
    from .dev import *  # noqa: F401, F403



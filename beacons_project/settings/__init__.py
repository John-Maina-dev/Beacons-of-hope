"""
Automatic environment dispatcher for `beacons_project.settings`.
Reads `.env` via django-environ and loads `.prod` or `.dev` based on `DJANGO_ENV`
(or `DEBUG` / `DJANGO_DEBUG` when `DJANGO_ENV` is unset).
"""

import os
from pathlib import Path

import environ

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
_ENV_FILE = _BASE_DIR / '.env'
if _ENV_FILE.exists():
    environ.Env.read_env(str(_ENV_FILE))

_env_mode = os.environ.get('DJANGO_ENV', '').strip().lower()
if not _env_mode:
    _raw_debug = os.environ.get('DEBUG', os.environ.get('DJANGO_DEBUG', 'True')).strip().lower()
    _env_mode = 'production' if _raw_debug in ('false', '0', 'no') else 'development'

if _env_mode in ('prod', 'production'):
    from .prod import *  # noqa: F401, F403
else:
    from .dev import *  # noqa: F401, F403


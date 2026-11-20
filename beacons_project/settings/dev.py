"""
Local development settings for Beacons of Hope Network (BoHN).
Loaded automatically when DJANGO_ENV=development (or when DEBUG is True).
"""

import secrets
import sys
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401, F403
from .base import _env_bool, _env_list

DEBUG = _env_bool('DEBUG', 'DJANGO_DEBUG', default=True)

ALLOWED_HOSTS = _env_list(
    'ALLOWED_HOSTS',
    'DJANGO_ALLOWED_HOSTS',
    default=['127.0.0.1', 'localhost', 'testserver'],
)
CSRF_TRUSTED_ORIGINS = _env_list(
    'CSRF_TRUSTED_ORIGINS',
    'DJANGO_CSRF_TRUSTED_ORIGINS',
    default=['http://127.0.0.1:8000', 'http://localhost:8000'],
)

# Allow active sandbox tunnel host configured in MPESA_CALLBACK_BASE_URL during local development.
if DEBUG and MPESA_CALLBACK_BASE_URL:
    _cb_parsed = urlparse(MPESA_CALLBACK_BASE_URL)
    if _cb_parsed.hostname and _cb_parsed.hostname not in ALLOWED_HOSTS:
        ALLOWED_HOSTS = [*ALLOWED_HOSTS, _cb_parsed.hostname]
    if _cb_parsed.scheme in ('http', 'https') and _cb_parsed.netloc:
        _cb_origin = f'{_cb_parsed.scheme}://{_cb_parsed.netloc}'
        if _cb_origin not in CSRF_TRUSTED_ORIGINS:
            CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, _cb_origin]

# Require an explicit SECRET_KEY from .env for local server runs; allow diagnostic/test CLIs to bootstrap cleanly.
_DIAGNOSTIC_OR_BUILD_CMDS = {'test', 'collectstatic', 'check_env', 'generate_keys', 'mpesa_check'}
if not SECRET_KEY:
    if any(cmd in sys.argv for cmd in _DIAGNOSTIC_OR_BUILD_CMDS):
        SECRET_KEY = secrets.token_urlsafe(50)
    else:
        raise ImproperlyConfigured(
            'SECRET_KEY is not configured. Copy .env.example to .env and generate keys via: '
            'python manage.py generate_keys'
        )

STORAGES = {
    'default': {
        'BACKEND': 'storages.backends.s3.S3Storage'
        if USE_S3_MEDIA
        else 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
    },
}

SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', default=False)
SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', default=False)
CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', default=False)
SECURE_HSTS_SECONDS = env.int('SECURE_HSTS_SECONDS', default=0)


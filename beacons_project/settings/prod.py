"""
Production settings for Beacons of Hope Network (BoHN).
Loaded automatically when DJANGO_ENV=production or DEBUG=False.
Enforces cryptographic SECRET_KEY, HTTPS cookie/header hardening, and WhiteNoise caching.
"""

import secrets
import sys

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401, F403
from .base import (
    IS_VERCEL,
    _env_bool,
    build_allowed_hosts,
    build_csrf_trusted_origins,
    env,
)

# Guarantee DEBUG defaults to False in production and can never leak debug pages on Vercel
DEBUG = False if IS_VERCEL else _env_bool('DEBUG', 'DJANGO_DEBUG', default=False)

ALLOWED_HOSTS = build_allowed_hosts()
CSRF_TRUSTED_ORIGINS = build_csrf_trusted_origins()

_PLACEHOLDER_PREFIXES = (
    'django-insecure-',
    'replace-with-',
    'change-me',
    'build-only-',
)

_ALLOW_UNCONFIGURED_CMDS = {'test', 'collectstatic', 'check_env', 'vercel_check', 'generate_keys', 'mpesa_check'}
_IS_DIAGNOSTIC_OR_BUILD = any(cmd in sys.argv for cmd in _ALLOW_UNCONFIGURED_CMDS)

if not SECRET_KEY:
    if _IS_DIAGNOSTIC_OR_BUILD:
        SECRET_KEY = secrets.token_urlsafe(50)
    else:
        raise ImproperlyConfigured(
            'SECRET_KEY must be configured in environment variables when running in production mode.'
        )
elif not _IS_DIAGNOSTIC_OR_BUILD:
    if len(SECRET_KEY) < 32 or any(SECRET_KEY.lower().startswith(p) for p in _PLACEHOLDER_PREFIXES):
        raise ImproperlyConfigured(
            'SECRET_KEY is weak or still set to a placeholder. Generate a new one via: python manage.py generate_keys'
        )

if not ALLOWED_HOSTS and not _IS_DIAGNOSTIC_OR_BUILD and 'check' not in sys.argv:
    raise ImproperlyConfigured('ALLOWED_HOSTS must be set when running in production.')

STORAGES = {
    'default': {
        'BACKEND': 'storages.backends.s3.S3Storage'
        if USE_S3_MEDIA
        else 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': (
            'django.contrib.staticfiles.storage.StaticFilesStorage'
            if 'test' in sys.argv
            else 'whitenoise.storage.CompressedManifestStaticFilesStorage'
        ),
    },
}

# Long-lived immutable cache headers for versioned (hashed) WhiteNoise static assets
WHITENOISE_MAX_AGE = env.int('WHITENOISE_MAX_AGE', default=31536000)
WHITENOISE_AUTOREFRESH = False
WHITENOISE_MANIFEST_STRICT = env.bool('WHITENOISE_MANIFEST_STRICT', default=False)

SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', default=True)
SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', default=not DEBUG)
CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', default=not DEBUG)
SECURE_HSTS_SECONDS = env.int('SECURE_HSTS_SECONDS', default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')


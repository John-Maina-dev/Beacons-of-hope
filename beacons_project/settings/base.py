"""
Base Django settings for Beacons of Hope Network (BoHN).
All environment-specific and sensitive values are loaded from `.env` or process
environment variables via `django-environ`. Never commit live secrets here.
"""

import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from celery.schedules import crontab
import environ

# Build paths inside the project: BASE_DIR points to repository root.
BASE_DIR = Path(__file__).resolve().parent.parent.parent
IS_VERCEL = any(os.environ.get(k, '').strip() for k in ('VERCEL', 'VERCEL_ENV', 'VERCEL_URL'))

env = environ.Env(
    DJANGO_ENV=(str, 'production' if IS_VERCEL else 'development'),
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, []),
    CSRF_TRUSTED_ORIGINS=(list, []),
    SITE_URL=(str, 'http://127.0.0.1:8000'),
    TIME_ZONE=(str, 'UTC'),
    DB_CONN_MAX_AGE=(int, 0 if IS_VERCEL else 600),
    DB_SSL_REQUIRE=(bool, IS_VERCEL),
    EMAIL_PORT=(int, 587),
    EMAIL_USE_TLS=(bool, True),
    EMAIL_USE_SSL=(bool, False),
    SECURE_SSL_REDIRECT=(bool, True),
    SECURE_HSTS_SECONDS=(int, 31536000),
    USE_S3_MEDIA=(bool, False),
    MPESA_MIN_KES_AMOUNT=(int, 10),
    MPESA_PENDING_TIMEOUT_MINUTES=(int, 15),
    MPESA_CALLBACK_ALLOWED_IPS=(list, []),
    SENTRY_TRACES_SAMPLE_RATE=(float, 0.1),
    DJANGO_LOG_LEVEL=(str, 'INFO'),
)

ENV_FILE = BASE_DIR / '.env'
if ENV_FILE.exists():
    environ.Env.read_env(str(ENV_FILE))


def _env_str(*keys: str, default: str = '') -> str:
    """Return the first non-empty environment value among candidate variable names."""
    for key in keys:
        if key in os.environ and os.environ[key].strip() != '':
            return os.environ[key].strip()
    return default


def _env_bool(*keys: str, default: bool = False) -> bool:
    """Return the first explicitly defined boolean among candidate environment names."""
    for key in keys:
        if key in os.environ and os.environ[key].strip() != '':
            return env.bool(key, default=default)
    return default


def _env_list(*keys: str, default=None) -> list[str]:
    """Return the first non-empty comma-separated list among candidate environment names."""
    for key in keys:
        if key in os.environ and os.environ[key].strip() != '':
            return env.list(key, default=[])
    return list(default or [])


def _split_csv_env(*keys: str) -> list[str]:
    """Collect and deduplicate comma-separated items across all matching env variables."""
    items: list[str] = []
    seen: set[str] = set()
    for key in keys:
        raw = os.environ.get(key, '')
        if not raw:
            continue
        for part in raw.split(','):
            val = part.strip()
            if val and val.lower() not in seen:
                seen.add(val.lower())
                items.append(val)
    return items


def _normalize_host(raw: str) -> str:
    """Normalize a host or URL into a valid Django ALLOWED_HOSTS entry without scheme/path/port."""
    val = (raw or '').strip()
    if not val:
        return ''
    if '://' in val:
        parsed = urlparse(val)
        host = (parsed.hostname or '').strip()
    else:
        host = val.split('/', 1)[0].strip()
        if ':' in host and not host.startswith('['):
            host = host.split(':', 1)[0].strip()
    return host.lower()


def _normalize_origin(raw: str, *, default_scheme: str = 'https') -> str:
    """Normalize a domain or origin into a valid Django CSRF_TRUSTED_ORIGINS value."""
    val = (raw or '').strip().rstrip('/')
    if not val:
        return ''
    if '://' not in val:
        bare = _normalize_host(val)
        if not bare:
            return ''
        if bare.startswith('.'):
            bare = f'*{bare}'
        scheme = 'http' if bare in ('127.0.0.1', 'localhost') else default_scheme
        return f'{scheme}://{bare}'
    parsed = urlparse(val)
    if parsed.scheme in ('http', 'https') and parsed.netloc:
        return f'{parsed.scheme.lower()}://{parsed.netloc.lower()}'
    return ''


def _dedupe_preserving_order(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for v in values:
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out


def build_allowed_hosts(*, extra_defaults=None, environ_override=None) -> list[str]:
    """
    Build ALLOWED_HOSTS from comma-separated env vars (`ALLOWED_HOSTS`, `DJANGO_ALLOWED_HOSTS`),
    always including `.vercel.app` and active `VERCEL_URL` / `VERCEL_*_URL` hosts, plus
    `CUSTOM_DOMAIN` / `CUSTOM_DOMAINS` and non-local `SITE_URL` from `.env`.
    """
    env_map = os.environ if environ_override is None else environ_override
    candidates: list[str] = []

    def _csv(*keys):
        for k in keys:
            raw = env_map.get(k, '')
            if raw:
                for p in raw.split(','):
                    h = _normalize_host(p)
                    if h:
                        candidates.append(h)

    _csv('ALLOWED_HOSTS', 'DJANGO_ALLOWED_HOSTS', 'CUSTOM_DOMAIN', 'CUSTOM_DOMAINS', 'DJANGO_CUSTOM_DOMAIN')

    for vercel_key in ('VERCEL_URL', 'VERCEL_BRANCH_URL', 'VERCEL_PROJECT_PRODUCTION_URL'):
        h = _normalize_host(env_map.get(vercel_key, ''))
        if h:
            candidates.append(h)

    site_host = _normalize_host(env_map.get('SITE_URL', ''))
    if site_host and site_host not in ('127.0.0.1', 'localhost'):
        candidates.append(site_host)

    # Always include .vercel.app wildcard for Vercel preview & production deployments
    candidates.append('.vercel.app')

    for item in (extra_defaults or []):
        h = _normalize_host(item)
        if h:
            candidates.append(h)

    if 'test' in sys.argv:
        candidates.append('testserver')

    return _dedupe_preserving_order(candidates)


def build_csrf_trusted_origins(*, extra_defaults=None, environ_override=None) -> list[str]:
    """
    Build CSRF_TRUSTED_ORIGINS from comma-separated env vars (`CSRF_TRUSTED_ORIGINS`,
    `DJANGO_CSRF_TRUSTED_ORIGINS`), always including `https://*.vercel.app`, `VERCEL_URL`,
    `CUSTOM_DOMAIN` / `CUSTOM_DOMAINS`, and public `SITE_URL`.
    """
    env_map = os.environ if environ_override is None else environ_override
    candidates: list[str] = []

    for k in ('CSRF_TRUSTED_ORIGINS', 'DJANGO_CSRF_TRUSTED_ORIGINS'):
        raw = env_map.get(k, '')
        if raw:
            for p in raw.split(','):
                origin = _normalize_origin(p)
                if origin:
                    candidates.append(origin)

    for k in ('CUSTOM_DOMAIN', 'CUSTOM_DOMAINS', 'DJANGO_CUSTOM_DOMAIN'):
        raw = env_map.get(k, '')
        if raw:
            for p in raw.split(','):
                origin = _normalize_origin(p, default_scheme='https')
                if origin:
                    candidates.append(origin)

    for vercel_key in ('VERCEL_URL', 'VERCEL_BRANCH_URL', 'VERCEL_PROJECT_PRODUCTION_URL'):
        h = _normalize_host(env_map.get(vercel_key, ''))
        if h:
            candidates.append(f'https://{h}')

    site_origin = _normalize_origin(env_map.get('SITE_URL', ''))
    if site_origin and '127.0.0.1' not in site_origin and 'localhost' not in site_origin:
        candidates.append(site_origin)

    candidates.append('https://*.vercel.app')

    for item in (extra_defaults or []):
        origin = _normalize_origin(item, default_scheme='http')
        if origin:
            candidates.append(origin)

    return _dedupe_preserving_order(candidates)


# Environment mode & core identifiers
DJANGO_ENV = 'production' if IS_VERCEL else _env_str('DJANGO_ENV', default='development').lower()
_custom_primary = (_split_csv_env('CUSTOM_DOMAIN', 'CUSTOM_DOMAINS', 'DJANGO_CUSTOM_DOMAIN') or [''])[0]
_vercel_fallback_host = _normalize_host(
    _env_str('VERCEL_PROJECT_PRODUCTION_URL', 'VERCEL_URL', default='')
)
_default_site_url = (
    _normalize_origin(_custom_primary, default_scheme='https')
    or (f'https://{_vercel_fallback_host}' if _vercel_fallback_host else 'http://127.0.0.1:8000')
)
SITE_URL = (_env_str('SITE_URL', default='') or _default_site_url).rstrip('/')
CUSTOM_DOMAINS = _split_csv_env('CUSTOM_DOMAIN', 'CUSTOM_DOMAINS', 'DJANGO_CUSTOM_DOMAIN')
SECRET_KEY = _env_str('SECRET_KEY', 'DJANGO_SECRET_KEY', default='')

# Encryption keys for sensitive database fields (Fernet)
FIELD_ENCRYPTION_KEY = _env_str('FIELD_ENCRYPTION_KEY', default='')
EMAIL_ENCRYPTION_KEY = _env_str('EMAIL_ENCRYPTION_KEY', default='') or FIELD_ENCRYPTION_KEY
PAYMENT_ENCRYPTION_KEY = _env_str('PAYMENT_ENCRYPTION_KEY', default='') or FIELD_ENCRYPTION_KEY

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Modular project apps
    'core.apps.CoreConfig',
    'accounts.apps.AccountsConfig',
    'dashboard.apps.DashboardConfig',
    'gallery.apps.GalleryConfig',
    'mailer.apps.MailerConfig',
    'notifications.apps.NotificationsConfig',
    'programs.apps.ProgramsConfig',
    'admissions.apps.AdmissionsConfig',
    'volunteers.apps.VolunteersConfig',
    'donations.apps.DonationsConfig',
    'partnerships.apps.PartnershipsConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.middleware.ImpersonationMiddleware',
    'core.middleware.MaintenanceModeMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'core.middleware.SessionInactivityMiddleware',
    'accounts.middleware.ApprovalStatusMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'beacons_project.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.global_settings',
            ],
            'builtins': [
                'core.templatetags.bohn_tags',
            ],
        },
    },
]

WSGI_APPLICATION = 'beacons_project.wsgi.application'
ASGI_APPLICATION = 'beacons_project.asgi.application'

# Database configuration: supports DATABASE_URL OR individual DB_ENGINE/DB_NAME/DB_USER/DB_PASSWORD/DB_HOST/DB_PORT
_ENGINE_ALIASES = {
    'postgres': 'django.db.backends.postgresql',
    'postgresql': 'django.db.backends.postgresql',
    'psql': 'django.db.backends.postgresql',
    'pgsql': 'django.db.backends.postgresql',
    'mysql': 'django.db.backends.mysql',
    'mariadb': 'django.db.backends.mysql',
    'sqlite': 'django.db.backends.sqlite3',
    'sqlite3': 'django.db.backends.sqlite3',
}
_DATABASE_URL = _env_str('DATABASE_URL', 'POSTGRES_URL', 'POSTGRES_PRISMA_URL', default='')
_DB_ENGINE_RAW = _env_str('DB_ENGINE', default='')
_DB_NAME_RAW = _env_str('DB_NAME', default='')
DB_ENGINE = _ENGINE_ALIASES.get(_DB_ENGINE_RAW.lower(), _DB_ENGINE_RAW) if _DB_ENGINE_RAW else ''
DB_NAME = _DB_NAME_RAW
DB_USER = _env_str('DB_USER', default='')
DB_PASSWORD = _env_str('DB_PASSWORD', default='')
DB_HOST = _env_str('DB_HOST', default='')
DB_PORT = _env_str('DB_PORT', default='')

_SQLITE_OPTIONS = {
    'timeout': 30,
    'transaction_mode': 'IMMEDIATE',
    'init_command': (
        'PRAGMA journal_mode=WAL; '
        'PRAGMA synchronous=NORMAL; '
        'PRAGMA busy_timeout=30000; '
        'PRAGMA foreign_keys=ON;'
    ),
}

if _DATABASE_URL:
    _db_config = env.db_url_config(_DATABASE_URL)
    if _db_config.get('ENGINE') == 'django.db.backends.sqlite3':
        _db_name = str(_db_config.get('NAME', 'db.sqlite3'))
        if _db_name != ':memory:' and not Path(_db_name).is_absolute():
            _db_config['NAME'] = str(BASE_DIR / _db_name)
        _db_config.setdefault('OPTIONS', {}).update(_SQLITE_OPTIONS)
    else:
        _default_conn_age = 0 if IS_VERCEL else 600
        _conn_max_age = int(_env_str('DB_CONN_MAX_AGE', default=str(_default_conn_age)))
        _db_config['CONN_MAX_AGE'] = _conn_max_age
        if _conn_max_age > 0:
            _db_config['CONN_HEALTH_CHECKS'] = True
        _engine = _db_config.get('ENGINE', '')
        _existing_ssl = (_db_config.get('OPTIONS') or {}).get('sslmode')
        _db_host = str(_db_config.get('HOST') or '')
        _is_remote_pg = 'postgresql' in _engine and _db_host not in ('', '127.0.0.1', 'localhost', 'db')
        if 'postgresql' in _engine and not _existing_ssl and (IS_VERCEL or _env_bool('DB_SSL_REQUIRE', default=_is_remote_pg)):
            _db_config.setdefault('OPTIONS', {})['sslmode'] = 'require'
    DATABASES = {'default': _db_config}
elif DB_ENGINE or DB_NAME:
    _resolved_engine = DB_ENGINE or 'django.db.backends.postgresql'
    if 'sqlite3' in _resolved_engine:
        _sqlite_target = DB_NAME or 'db.sqlite3'
        _sqlite_path = (
            _sqlite_target
            if _sqlite_target == ':memory:' or Path(_sqlite_target).is_absolute()
            else str(BASE_DIR / _sqlite_target)
        )
        DATABASES = {
            'default': {
                'ENGINE': 'django.db.backends.sqlite3',
                'NAME': _sqlite_path,
                'OPTIONS': _SQLITE_OPTIONS,
            }
        }
    else:
        _db_cfg = {
            'ENGINE': _resolved_engine,
            'NAME': DB_NAME,
            'USER': DB_USER,
            'PASSWORD': DB_PASSWORD,
            'HOST': DB_HOST or '127.0.0.1',
            'PORT': DB_PORT or ('3306' if 'mysql' in _resolved_engine else '5432'),
            'CONN_MAX_AGE': int(_env_str('DB_CONN_MAX_AGE', default=('0' if IS_VERCEL else '600'))),
        }
        if env.bool('DB_SSL_REQUIRE', default=False) and 'postgresql' in _resolved_engine:
            _db_cfg['OPTIONS'] = {'sslmode': 'require'}
        DATABASES = {'default': _db_cfg}
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
            'OPTIONS': _SQLITE_OPTIONS,
        }
    }

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = env('TIME_ZONE', default='UTC')
USE_I18N = True
USE_TZ = True

# Static & Media storage paths (read-only filesystem safe for Vercel serverless)
_static_url_raw = _env_str('STATIC_URL', default='/static/')
if _static_url_raw and not _static_url_raw.startswith(('http://', 'https://', '/')):
    _static_url_raw = f'/{_static_url_raw}'
STATIC_URL = _static_url_raw
STATICFILES_DIRS = [BASE_DIR / 'static']
_static_root_raw = _env_str('STATIC_ROOT', default='staticfiles')
STATIC_ROOT = Path(_static_root_raw) if Path(_static_root_raw).is_absolute() else (BASE_DIR / _static_root_raw)
try:
    STATIC_ROOT.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

_media_root_raw = _env_str('MEDIA_ROOT', default='media')
MEDIA_ROOT = Path(_media_root_raw) if Path(_media_root_raw).is_absolute() else (BASE_DIR / _media_root_raw)
try:
    if IS_VERCEL:
        MEDIA_ROOT = Path(tempfile.gettempdir()) / 'bohn_media'
    MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
except OSError:
    MEDIA_ROOT = Path(tempfile.gettempdir()) / 'bohn_media'
    MEDIA_ROOT.mkdir(parents=True, exist_ok=True)

_s3_creds_present = bool(
    _env_str('AWS_STORAGE_BUCKET_NAME', default='')
    and _env_str('AWS_ACCESS_KEY_ID', default='')
    and _env_str('AWS_SECRET_ACCESS_KEY', default='')
)
USE_S3_MEDIA = (
    False
    if 'test' in sys.argv
    else _env_bool('USE_S3_MEDIA', default=(IS_VERCEL and _s3_creds_present))
)
if USE_S3_MEDIA:
    AWS_ACCESS_KEY_ID = _env_str('AWS_ACCESS_KEY_ID', default='')
    AWS_SECRET_ACCESS_KEY = _env_str('AWS_SECRET_ACCESS_KEY', default='')
    AWS_STORAGE_BUCKET_NAME = _env_str('AWS_STORAGE_BUCKET_NAME', default='')
    AWS_S3_REGION_NAME = _env_str('AWS_S3_REGION_NAME', default='af-south-1')
    AWS_S3_ENDPOINT_URL = _env_str('AWS_S3_ENDPOINT_URL', default='') or None
    AWS_S3_CUSTOM_DOMAIN = _env_str('AWS_S3_CUSTOM_DOMAIN', default='') or None
    AWS_S3_FILE_OVERWRITE = False
    AWS_DEFAULT_ACL = _env_str('AWS_DEFAULT_ACL', default='') or None
    AWS_S3_SIGNATURE_VERSION = _env_str('AWS_S3_SIGNATURE_VERSION', default='s3v4')
    AWS_S3_ADDRESSING_STYLE = _env_str('AWS_S3_ADDRESSING_STYLE', default='auto')
    AWS_QUERYSTRING_AUTH = _env_bool('AWS_QUERYSTRING_AUTH', default=(not bool(AWS_S3_CUSTOM_DOMAIN)))
    AWS_S3_OBJECT_PARAMETERS = {'CacheControl': 'public, max-age=31536000'}

_raw_media_url = _env_str('MEDIA_URL', default='/media/')
if USE_S3_MEDIA and AWS_S3_CUSTOM_DOMAIN and _raw_media_url == '/media/':
    MEDIA_URL = f'https://{AWS_S3_CUSTOM_DOMAIN.rstrip("/")}/'
else:
    MEDIA_URL = _raw_media_url

# Email fallback configuration (DatabaseConfiguredEmailBackend reads DB first, then falls back here)
EMAIL_BACKEND = env('EMAIL_BACKEND', default='mailer.backend.DatabaseConfiguredEmailBackend')
EMAIL_HOST = env('EMAIL_HOST', default='')
EMAIL_PORT = env.int('EMAIL_PORT', default=587)
EMAIL_HOST_USER = env('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD', default='')
EMAIL_USE_TLS = env.bool('EMAIL_USE_TLS', default=True)
EMAIL_USE_SSL = env.bool('EMAIL_USE_SSL', default=False)
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL', default='Beacons of Hope <noreply@beaconsofhope.org>')
SERVER_EMAIL = _env_str('SERVER_EMAIL', default='') or DEFAULT_FROM_EMAIL
ADMIN_EMAIL = _env_str('ADMIN_EMAIL', default='')
ADMINS = [('Beacons of Hope Admin', ADMIN_EMAIL)] if ADMIN_EMAIL else []

# Cache (Redis in production when CACHE_URL or REDIS_URL is set, LocMemCache during tests, FileBasedCache locally outside OneDrive)
REDIS_URL = env('REDIS_URL', default='').strip()
CACHE_URL = _env_str('CACHE_URL', default='') or REDIS_URL
if 'test' in sys.argv:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'bohn-test-cache',
        }
    }
elif CACHE_URL and CACHE_URL.startswith(('redis://', 'rediss://')):
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': CACHE_URL,
        }
    }
else:
    _local_cache_dir = _env_str('DJANGO_CACHE_DIR', default='')
    _cache_path = (
        Path(_local_cache_dir)
        if _local_cache_dir
        else (Path(tempfile.gettempdir()) / 'bohn_django_cache')
    )
    _cache_path.mkdir(parents=True, exist_ok=True)
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
            'LOCATION': _cache_path,
        }
    }

# Background Tasks (Celery + Redis)
CELERY_BROKER_URL = _env_str('CELERY_BROKER_URL', default='') or REDIS_URL
CELERY_RESULT_BACKEND = _env_str('CELERY_RESULT_BACKEND', default='') or REDIS_URL or 'rpc://'
CELERY_TASK_ALWAYS_EAGER = (not bool(CELERY_BROKER_URL)) or ('test' in sys.argv)
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = env('CELERY_TIMEZONE', default='Africa/Nairobi')
CELERY_BEAT_SCHEDULE = {
    'poll-pending-mpesa-transactions': {
        'task': 'donations.tasks.poll_pending_mpesa_transactions',
        'schedule': 60.0,
    },
    'poll-pending-paypal-orders': {
        'task': 'donations.tasks.poll_pending_paypal_orders',
        'schedule': 120.0,
    },
    'send-monthly-recurring-reminders': {
        'task': 'donations.tasks.send_monthly_recurring_reminders',
        'schedule': crontab(hour=8, minute=0),
    },
}

# Payment Gateways, SMS, Analytics & CAPTCHA (loaded from env as fallback to Dashboard singletons)
MPESA_ENV = env('MPESA_ENV', default='sandbox')
MPESA_TRANSACTION_TYPE = env('MPESA_TRANSACTION_TYPE', default='CustomerPayBillOnline')
MPESA_SHORTCODE = env('MPESA_SHORTCODE', default='')
MPESA_STORE_NUMBER = env('MPESA_STORE_NUMBER', default='')
MPESA_CONSUMER_KEY = env('MPESA_CONSUMER_KEY', default='')
MPESA_CONSUMER_SECRET = env('MPESA_CONSUMER_SECRET', default='')
MPESA_PASSKEY = env('MPESA_PASSKEY', default='')
MPESA_CALLBACK_BASE_URL = env('MPESA_CALLBACK_BASE_URL', default='') or SITE_URL
MPESA_CALLBACK_SECRET = _env_str('MPESA_CALLBACK_SECRET', 'MPESA_CALLBACK_TOKEN', default='')
MPESA_CALLBACK_TOKEN = MPESA_CALLBACK_SECRET
MPESA_CALLBACK_ALLOWED_IPS = env.list('MPESA_CALLBACK_ALLOWED_IPS', default=[])
MPESA_MIN_AMOUNT = int(_env_str('MPESA_MIN_AMOUNT', 'MPESA_MIN_KES_AMOUNT', default='10'))
MPESA_MIN_KES_AMOUNT = MPESA_MIN_AMOUNT
MPESA_PENDING_TIMEOUT_MINUTES = env.int('MPESA_PENDING_TIMEOUT_MINUTES', default=15)

PAYPAL_ENV = _env_str('PAYPAL_ENV', 'PAYPAL_MODE', default='sandbox').lower() or 'sandbox'
PAYPAL_MODE = PAYPAL_ENV
PAYPAL_CLIENT_ID = _env_str('PAYPAL_CLIENT_ID', default='')
PAYPAL_CLIENT_SECRET = _env_str('PAYPAL_CLIENT_SECRET', default='')
PAYPAL_WEBHOOK_ID = _env_str('PAYPAL_WEBHOOK_ID', default='')
PAYPAL_CURRENCY = (_env_str('PAYPAL_CURRENCY', default='USD').upper() or 'USD')

AT_USERNAME = env('AT_USERNAME', default='')
AT_API_KEY = env('AT_API_KEY', default='')
AT_SENDER_ID = env('AT_SENDER_ID', default='')

RECAPTCHA_PUBLIC_KEY = env('RECAPTCHA_PUBLIC_KEY', default='')
RECAPTCHA_PRIVATE_KEY = env('RECAPTCHA_PRIVATE_KEY', default='')
GOOGLE_ANALYTICS_ID = env('GOOGLE_ANALYTICS_ID', default='')

# Authentication & Redirects
LOGIN_URL = 'accounts:login'
LOGIN_REDIRECT_URL = 'accounts:portal'
LOGOUT_REDIRECT_URL = 'accounts:login'
PASSWORD_RESET_TIMEOUT = 3600  # Single-use reset links expire in 1 hour

# Security & Session Inactivity Baseline
SESSION_IDLE_TIMEOUT_MINUTES = env.int('SESSION_IDLE_TIMEOUT_MINUTES', default=15)
SESSION_COOKIE_AGE = env.int('SESSION_COOKIE_AGE', default=86400)
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
X_FRAME_OPTIONS = 'DENY'
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_BROWSER_XSS_FILTER = True
SECURE_REFERRER_POLICY = 'same-origin'

# High-Capacity Streaming Media & Bulk Upload Pipeline
# Files above 2.5 MB stream directly to temporary disk files instead of occupying Python RAM,
# while permitting unlimited file counts (uploaded individually/in parallel) and sensible request body bounds.
DATA_UPLOAD_MAX_NUMBER_FILES = None
DATA_UPLOAD_MAX_MEMORY_SIZE = env.int('DATA_UPLOAD_MAX_MEMORY_SIZE', default=52428800)  # 50 MB non-file body cap
FILE_UPLOAD_MAX_MEMORY_SIZE = env.int('FILE_UPLOAD_MAX_MEMORY_SIZE', default=2621440)   # 2.5 MB RAM stream threshold

# Server runtime variables (for Docker / Gunicorn / PaaS hosting)
GUNICORN_WORKERS = env.int('GUNICORN_WORKERS', default=3)
PORT = env.int('PORT', default=8000)

# Rotating Structured Logging (console-only on read-only serverless runtimes; never logs gateway secrets or PINs)
LOGS_DIR = BASE_DIR / 'logs'
_use_file_logs = False
if not IS_VERCEL and 'test' not in sys.argv:
    try:
        LOGS_DIR.mkdir(exist_ok=True)
        _use_file_logs = os.access(LOGS_DIR, os.W_OK)
    except OSError:
        _use_file_logs = False

_LOGGING_HANDLERS = {
    'console': {
        'class': 'logging.StreamHandler',
        'formatter': 'standard',
    },
}
if _use_file_logs:
    _LOGGING_HANDLERS['app_file'] = {
        'class': 'logging.handlers.RotatingFileHandler',
        'filename': str(LOGS_DIR / 'bohn.log'),
        'maxBytes': 10 * 1024 * 1024,
        'backupCount': 10,
        'formatter': 'standard',
    }
    _LOGGING_HANDLERS['payments_file'] = {
        'class': 'logging.handlers.RotatingFileHandler',
        'filename': str(LOGS_DIR / 'payments.log'),
        'maxBytes': 10 * 1024 * 1024,
        'backupCount': 15,
        'formatter': 'standard',
    }

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {
            'format': '[{asctime}] {levelname} {name}: {message}',
            'style': '{',
        },
    },
    'handlers': _LOGGING_HANDLERS,
    'root': {
        'handlers': ['console', 'app_file'] if _use_file_logs else ['console'],
        'level': env('DJANGO_LOG_LEVEL', default='INFO'),
    },
    'loggers': {
        'donations': {
            'handlers': ['console', 'payments_file'] if _use_file_logs else ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'mailer': {
            'handlers': ['console', 'app_file'] if _use_file_logs else ['console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}

# Optional Sentry Error Monitoring
SENTRY_DSN = env('SENTRY_DSN', default='').strip()
if SENTRY_DSN:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.django import DjangoIntegration

        sentry_sdk.init(
            dsn=SENTRY_DSN,
            integrations=[DjangoIntegration()],
            traces_sample_rate=env.float('SENTRY_TRACES_SAMPLE_RATE', default=0.1),
            send_default_pii=False,
        )
    except ImportError:
        pass


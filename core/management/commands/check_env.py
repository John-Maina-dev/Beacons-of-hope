import json
import os
from dataclasses import asdict, dataclass

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

_PLACEHOLDER_MARKERS = (
    'replace-with-',
    'django-insecure-',
    'change_me',
    'change-me',
    'build-only-',
)


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | WARN | FAIL
    detail: str


def evaluate_environment() -> list[CheckResult]:
    """Run comprehensive environment, security, storage, email, and payment readiness checks."""
    results: list[CheckResult] = []
    env_mode = getattr(settings, 'DJANGO_ENV', 'development').lower()
    is_prod = env_mode in ('prod', 'production')
    env_file = settings.BASE_DIR / '.env'

    # 1. .env file & mode
    if env_file.exists():
        results.append(CheckResult('ENV_FILE', 'PASS', f'Found .env at {env_file} (DJANGO_ENV={env_mode}).'))
    else:
        results.append(
            CheckResult(
                'ENV_FILE',
                'WARN',
                '.env file not found at project root; reading process environment variables only.',
            )
        )

    # 2. DEBUG flag
    if is_prod and settings.DEBUG:
        results.append(CheckResult('DEBUG', 'FAIL', 'DEBUG=True while DJANGO_ENV=production! Set DEBUG=False.'))
    elif settings.DEBUG:
        results.append(CheckResult('DEBUG', 'PASS', 'DEBUG=True (acceptable in development mode).'))
    else:
        results.append(CheckResult('DEBUG', 'PASS', 'DEBUG=False (hardened).'))

    # 3. SECRET_KEY
    secret_key = getattr(settings, 'SECRET_KEY', '') or ''
    is_placeholder = any(marker in secret_key.lower() for marker in _PLACEHOLDER_MARKERS)
    if not secret_key:
        results.append(CheckResult('SECRET_KEY', 'FAIL', 'SECRET_KEY is empty. Run: python manage.py generate_keys'))
    elif is_placeholder:
        results.append(
            CheckResult(
                'SECRET_KEY',
                'FAIL',
                'SECRET_KEY is using a placeholder or insecure prefix. Run: python manage.py generate_keys',
            )
        )
    elif len(secret_key) < 50:
        results.append(
            CheckResult(
                'SECRET_KEY',
                'FAIL' if is_prod else 'WARN',
                f'SECRET_KEY length ({len(secret_key)}) is below 50 characters.',
            )
        )
    else:
        results.append(CheckResult('SECRET_KEY', 'PASS', f'Strong SECRET_KEY configured ({len(secret_key)} chars).'))

    # 4. FIELD_ENCRYPTION_KEY (Fernet validation)
    raw_enc_key = (
        getattr(settings, 'FIELD_ENCRYPTION_KEY', '')
        or getattr(settings, 'PAYMENT_ENCRYPTION_KEY', '')
        or getattr(settings, 'EMAIL_ENCRYPTION_KEY', '')
    ).strip()
    if not raw_enc_key:
        results.append(
            CheckResult(
                'FIELD_ENCRYPTION_KEY',
                'FAIL' if is_prod else 'WARN',
                'FIELD_ENCRYPTION_KEY is empty; secret fields will derive from SECRET_KEY. Run: python manage.py generate_keys',
            )
        )
    else:
        try:
            Fernet(raw_enc_key.encode('utf-8'))
            results.append(CheckResult('FIELD_ENCRYPTION_KEY', 'PASS', 'Valid Fernet 32-byte base64 encryption key configured.'))
        except Exception:
            results.append(
                CheckResult(
                    'FIELD_ENCRYPTION_KEY',
                    'FAIL',
                    'FIELD_ENCRYPTION_KEY is invalid for Fernet. Generate one via: python manage.py generate_keys',
                )
            )

    # 5. ALLOWED_HOSTS & CSRF_TRUSTED_ORIGINS & SITE_URL & SSL
    hosts = getattr(settings, 'ALLOWED_HOSTS', [])
    if is_prod and (not hosts or '*' in hosts):
        results.append(CheckResult('ALLOWED_HOSTS', 'FAIL', 'ALLOWED_HOSTS must list explicit domain(s) in production (not empty or *).'))
    elif hosts:
        results.append(CheckResult('ALLOWED_HOSTS', 'PASS', f"Configured: {', '.join(hosts)}"))
    else:
        results.append(CheckResult('ALLOWED_HOSTS', 'WARN', 'ALLOWED_HOSTS is empty.'))

    csrf_origins = getattr(settings, 'CSRF_TRUSTED_ORIGINS', [])
    site_url = getattr(settings, 'SITE_URL', '')
    if is_prod:
        if not csrf_origins or any(not o.startswith('https://') for o in csrf_origins):
            results.append(
                CheckResult(
                    'CSRF_TRUSTED_ORIGINS',
                    'FAIL',
                    'CSRF_TRUSTED_ORIGINS must contain https:// origins in production.',
                )
            )
        else:
            results.append(CheckResult('CSRF_TRUSTED_ORIGINS', 'PASS', f"Configured: {', '.join(csrf_origins)}"))

        if not site_url.startswith('https://') or '127.0.0.1' in site_url or 'localhost' in site_url:
            results.append(CheckResult('SITE_URL', 'FAIL', f'SITE_URL ({site_url or "unset"}) must be a public https:// URL in production.'))
        else:
            results.append(CheckResult('SITE_URL', 'PASS', f'SITE_URL={site_url}'))

        if not getattr(settings, 'SECURE_SSL_REDIRECT', False):
            results.append(CheckResult('SECURE_SSL_REDIRECT', 'WARN', 'SECURE_SSL_REDIRECT is False in production.'))
        else:
            results.append(CheckResult('SECURE_SSL_REDIRECT', 'PASS', 'SECURE_SSL_REDIRECT=True'))
    else:
        results.append(CheckResult('SITE_URL', 'PASS', f'SITE_URL={site_url} (development).'))

    # 6. Database engine, credentials & live connection
    db_cfg = settings.DATABASES['default']
    engine = db_cfg.get('ENGINE', '')
    db_password = db_cfg.get('PASSWORD', '')
    if is_prod and 'sqlite3' in engine:
        results.append(CheckResult('DATABASE', 'FAIL', 'SQLite is active in production mode. Set PostgreSQL/MySQL DATABASE_URL or DB_ENGINE/DB_NAME.'))
    elif is_prod and ('postgresql' in engine or 'mysql' in engine) and not db_password:
        results.append(CheckResult('DATABASE', 'FAIL', f'Database password is empty for {engine} in production mode.'))
    else:
        try:
            with connections['default'].cursor() as cursor:
                cursor.execute('SELECT 1')
                cursor.fetchone()
            results.append(CheckResult('DATABASE', 'PASS', f'Connected successfully ({engine.split(".")[-1]}).'))
        except Exception as exc:
            results.append(CheckResult('DATABASE', 'FAIL', f'Database connection failed: {exc}'))

    # 7. Storage directories / S3 media (serverless read-only FS aware)
    is_vercel = bool(getattr(settings, 'IS_VERCEL', False))
    if getattr(settings, 'USE_S3_MEDIA', False):
        missing_s3 = [
            k for k in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_STORAGE_BUCKET_NAME')
            if not getattr(settings, k, '')
        ]
        if missing_s3:
            results.append(CheckResult('MEDIA_STORAGE', 'FAIL', f'USE_S3_MEDIA=True but missing: {", ".join(missing_s3)}'))
        else:
            results.append(CheckResult('MEDIA_STORAGE', 'PASS', f'S3-compatible object storage active (bucket={settings.AWS_STORAGE_BUCKET_NAME}).'))
    elif is_vercel or is_prod:
        results.append(
            CheckResult(
                'MEDIA_STORAGE',
                'FAIL' if is_vercel else 'WARN',
                'USE_S3_MEDIA is False! Vercel has no persistent local disk — configure S3/R2/Spaces object storage.',
            )
        )
    else:
        try:
            settings.MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
            if os.access(settings.MEDIA_ROOT, os.W_OK):
                results.append(CheckResult('MEDIA_ROOT', 'PASS', f'Writable directory: {settings.MEDIA_ROOT}'))
            else:
                results.append(CheckResult('MEDIA_ROOT', 'FAIL', f'Directory not writable: {settings.MEDIA_ROOT}'))
        except Exception as exc:
            results.append(CheckResult('MEDIA_ROOT', 'FAIL', f'Invalid storage path {settings.MEDIA_ROOT}: {exc}'))

    if is_vercel:
        results.append(CheckResult('STATIC_ROOT', 'PASS', f'Serverless CDN + WhiteNoise configured (STATIC_ROOT={settings.STATIC_ROOT}).'))
    else:
        try:
            settings.STATIC_ROOT.mkdir(parents=True, exist_ok=True)
            if os.access(settings.STATIC_ROOT, os.W_OK):
                results.append(CheckResult('STATIC_ROOT', 'PASS', f'Writable directory: {settings.STATIC_ROOT}'))
            else:
                results.append(CheckResult('STATIC_ROOT', 'FAIL', f'Directory not writable: {settings.STATIC_ROOT}'))
        except Exception as exc:
            results.append(CheckResult('STATIC_ROOT', 'FAIL', f'Invalid storage path {settings.STATIC_ROOT}: {exc}'))

    # 8. Email / SMTP readiness
    email_host = getattr(settings, 'EMAIL_HOST', '')
    email_user = getattr(settings, 'EMAIL_HOST_USER', '')
    email_pass = getattr(settings, 'EMAIL_HOST_PASSWORD', '')
    db_email_active = False
    try:
        from mailer.models import EmailConfiguration

        em_cfg = EmailConfiguration.objects.first()
        db_email_active = bool(em_cfg and em_cfg.is_active and em_cfg.host and em_cfg.username)
    except Exception:
        pass

    if db_email_active:
        results.append(CheckResult('EMAIL_SMTP', 'PASS', 'Active SMTP configuration found in Dashboard EmailConfiguration.'))
    elif email_host and email_user and email_pass:
        results.append(CheckResult('EMAIL_SMTP', 'PASS', f'Fallback SMTP configured via .env ({email_host}).'))
    else:
        results.append(
            CheckResult(
                'EMAIL_SMTP',
                'WARN',
                'Neither Dashboard SMTP nor .env EMAIL_HOST/USER/PASSWORD is fully configured.',
            )
        )

    # 9. M-Pesa Daraja readiness (checks DB PaymentIntegrationConfig + .env fallback)
    mpesa_cfg = None
    try:
        from donations.models import PaymentIntegrationConfig

        mpesa_cfg = PaymentIntegrationConfig.objects.first()
    except Exception:
        pass

    mpesa_enabled = bool(mpesa_cfg.mpesa_enabled) if mpesa_cfg else bool(getattr(settings, 'MPESA_SHORTCODE', ''))
    mpesa_env = (mpesa_cfg.mpesa_environment if mpesa_cfg else getattr(settings, 'MPESA_ENV', 'sandbox')) or 'sandbox'
    shortcode = (mpesa_cfg.get_mpesa_shortcode() if mpesa_cfg else getattr(settings, 'MPESA_SHORTCODE', ''))
    c_key = (mpesa_cfg.get_mpesa_consumer_key() if mpesa_cfg else getattr(settings, 'MPESA_CONSUMER_KEY', ''))
    c_sec = (mpesa_cfg.get_mpesa_consumer_secret() if mpesa_cfg else getattr(settings, 'MPESA_CONSUMER_SECRET', ''))
    passkey = (mpesa_cfg.get_mpesa_passkey() if mpesa_cfg else getattr(settings, 'MPESA_PASSKEY', ''))
    cb_base = (mpesa_cfg.get_callback_base_url() if mpesa_cfg else getattr(settings, 'MPESA_CALLBACK_BASE_URL', ''))

    missing_mpesa = []
    if not shortcode:
        missing_mpesa.append('MPESA_SHORTCODE')
    if not c_key:
        missing_mpesa.append('MPESA_CONSUMER_KEY')
    if not c_sec:
        missing_mpesa.append('MPESA_CONSUMER_SECRET')
    if not passkey:
        missing_mpesa.append('MPESA_PASSKEY')
    if not cb_base:
        missing_mpesa.append('MPESA_CALLBACK_BASE_URL')

    if missing_mpesa:
        status = 'FAIL' if (is_prod and mpesa_enabled) else 'WARN'
        results.append(
            CheckResult(
                'MPESA_DARAJA',
                status,
                f"Missing M-Pesa values ({', '.join(missing_mpesa)}). Configure in .env or Dashboard -> Payment & SMS APIs.",
            )
        )
    else:
        if is_prod and mpesa_env != 'production':
            results.append(CheckResult('MPESA_DARAJA', 'WARN', 'M-Pesa credentials present, but MPESA_ENV is still "sandbox".'))
        elif is_prod and not cb_base.startswith('https://'):
            results.append(CheckResult('MPESA_DARAJA', 'FAIL', f'MPESA_CALLBACK_BASE_URL ({cb_base}) must use https:// in production.'))
        else:
            results.append(CheckResult('MPESA_DARAJA', 'PASS', f'M-Pesa configured ({mpesa_env}, shortcode {shortcode}).'))

    # 10. Redis & Celery
    broker = getattr(settings, 'CELERY_BROKER_URL', '')
    if broker:
        results.append(CheckResult('CELERY_REDIS', 'PASS', 'CELERY_BROKER_URL configured for async worker & beat tasks.'))
    else:
        results.append(
            CheckResult(
                'CELERY_REDIS',
                'WARN',
                'REDIS_URL / CELERY_BROKER_URL is blank (tasks execute eagerly in-process locally; configure Redis in production).',
            )
        )

    # 11. Optional Integrations summary
    optional_Configured = []
    for label, flag in (
        ('PayPal', bool(getattr(settings, 'PAYPAL_CLIENT_ID', '') or (mpesa_cfg and mpesa_cfg.get_paypal_client_id()))),
        ('AfricaTalking', bool(getattr(settings, 'AT_API_KEY', '') or (mpesa_cfg and mpesa_cfg.get_at_api_key()))),
        ('reCAPTCHA', bool(getattr(settings, 'RECAPTCHA_PUBLIC_KEY', '') and getattr(settings, 'RECAPTCHA_PRIVATE_KEY', ''))),
        ('GoogleAnalytics', bool(getattr(settings, 'GOOGLE_ANALYTICS_ID', ''))),
        ('Sentry', bool(getattr(settings, 'SENTRY_DSN', ''))),
    ):
        optional_Configured.append(f'{label}={"yes" if flag else "unset"}')
    results.append(CheckResult('OPTIONAL_INTEGRATIONS', 'PASS', ', '.join(optional_Configured)))

    return results


class Command(BaseCommand):
    help = 'Validate environment variables, secrets, database, email, storage, and M-Pesa configuration.'

    def add_arguments(self, parser):
        parser.add_argument('--strict', action='store_true', help='Treat WARN checks as failures too.')
        parser.add_argument('--json', action='store_true', dest='as_json', help='Output JSON array instead of formatted report.')

    def handle(self, *args, **options):
        checks = evaluate_environment()
        fail_count = sum(1 for c in checks if c.status == 'FAIL')
        warn_count = sum(1 for c in checks if c.status == 'WARN')
        pass_count = sum(1 for c in checks if c.status == 'PASS')

        if options.get('as_json'):
            self.stdout.write(json.dumps([asdict(c) for c in checks], indent=2))
        else:
            self.stdout.write('=== Beacons of Hope Environment Check ===')
            for item in checks:
                line = f'[{item.status}] {item.name}: {item.detail}'
                if item.status == 'FAIL':
                    self.stdout.write(self.style.ERROR(line))
                elif item.status == 'WARN':
                    self.stdout.write(self.style.WARNING(line))
                else:
                    self.stdout.write(self.style.SUCCESS(line))
            self.stdout.write(f'Summary -> PASS: {pass_count} | WARN: {warn_count} | FAIL: {fail_count}')

        if fail_count > 0 or (options.get('strict') and warn_count > 0):
            raise CommandError(f'Environment validation failed ({fail_count} FAIL, {warn_count} WARN).')


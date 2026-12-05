"""
Management command `vercel_check`:
Audits every setting, configuration file, and environment variable required for a
production-safe Django deployment on Vercel serverless functions (hosts, CSRF, debug,
WSGI entrypoint, WhiteNoise static files, hosted PostgreSQL DATABASE_URL, S3 direct
media storage, and serverless constraints). Never prints secret values.
"""
import importlib
import json
import os
from dataclasses import asdict, dataclass

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.management.commands.check_env import _PLACEHOLDER_MARKERS

ENV_CATALOG = [
    # (name, required_for_vercel_prod, category, description)
    ('DJANGO_ENV', True, 'Core', 'Set to "production" in Vercel Environment Variables'),
    ('DEBUG', True, 'Core', 'Must be "False" in production so no debug traceback is ever shown'),
    ('SECRET_KEY', True, 'Core', '50+ char cryptographic key (`python manage.py generate_keys`)'),
    ('FIELD_ENCRYPTION_KEY', True, 'Security', '32-byte URL-safe base64 Fernet key for DB secrets'),
    ('ALLOWED_HOSTS', True, 'Hosts/CSRF', 'Comma-separated domains (.vercel.app added automatically)'),
    ('CSRF_TRUSTED_ORIGINS', True, 'Hosts/CSRF', 'Comma-separated https:// origins (https://*.vercel.app added automatically)'),
    ('CUSTOM_DOMAIN', False, 'Hosts/CSRF', 'Optional primary custom domain(s), e.g. beaconsofhope.org,www.beaconsofhope.org'),
    ('SITE_URL', True, 'Core', 'Public https:// URL used in emails, PDF receipts, and payment callbacks'),
    ('DATABASE_URL', True, 'Database', 'Hosted PostgreSQL URI (Neon / Supabase / Vercel Postgres) with sslmode=require'),
    ('DB_CONN_MAX_AGE', False, 'Database', 'Recommended "0" on Vercel serverless so pooled connections do not exhaust'),
    ('DB_SSL_REQUIRE', False, 'Database', 'Recommended "True" (auto-enabled on Vercel PostgreSQL)'),
    ('USE_S3_MEDIA', True, 'Media (S3)', 'Must be "True" on Vercel (S3 / Cloudflare R2 / DO Spaces)'),
    ('AWS_ACCESS_KEY_ID', True, 'Media (S3)', 'S3/R2 access key ID'),
    ('AWS_SECRET_ACCESS_KEY', True, 'Media (S3)', 'S3/R2 secret access key'),
    ('AWS_STORAGE_BUCKET_NAME', True, 'Media (S3)', 'Target bucket name for uploads & gallery media'),
    ('AWS_S3_REGION_NAME', False, 'Media (S3)', 'Bucket region (use "auto" for Cloudflare R2, e.g. "af-south-1" for AWS)'),
    ('AWS_S3_ENDPOINT_URL', False, 'Media (S3)', 'Custom S3 endpoint (required for Cloudflare R2, DO Spaces, B2, MinIO)'),
    ('AWS_S3_CUSTOM_DOMAIN', False, 'Media (S3)', 'Public CDN domain (e.g. pub-xxx.r2.dev or media.beaconsofhope.org)'),
    ('REDIS_URL', False, 'Cache/Jobs', 'Upstash Redis URL for shared cache, rate-limits & Celery broker'),
    ('CELERY_BROKER_URL', False, 'Cache/Jobs', 'External Celery broker (needed for async emails & scheduled polling)'),
    ('EMAIL_HOST', False, 'Email', 'SMTP host fallback (or configure live in Dashboard -> Mailer & SMTP)'),
    ('EMAIL_HOST_USER', False, 'Email', 'SMTP username'),
    ('EMAIL_HOST_PASSWORD', False, 'Email', 'SMTP password / App Password'),
    ('MPESA_ENV', False, 'Payments', '"sandbox" or "production"'),
    ('MPESA_CALLBACK_BASE_URL', False, 'Payments', 'Public https:// domain for Daraja STK callbacks'),
    ('MPESA_CALLBACK_SECRET', False, 'Payments', 'Shared callback token (`generate_keys --include-callback-token`)'),
    ('PAYPAL_ENV', False, 'Payments', '"sandbox" or "live"'),
    ('SENTRY_DSN', False, 'Observability', 'Optional Sentry DSN for serverless error alerting'),
]


@dataclass
class VercelCheckItem:
    name: str
    status: str  # PASS | WARN | FAIL
    detail: str


def _env_var_status(name: str) -> dict:
    raw = os.environ.get(name, '').strip()
    is_placeholder = bool(raw and any(m in raw.lower() for m in _PLACEHOLDER_MARKERS))
    if not raw:
        setting_val = getattr(settings, name, '')
        if isinstance(setting_val, bool):
            present = bool(setting_val) if name == 'USE_S3_MEDIA' else (name in os.environ)
        else:
            present = bool(str(setting_val or '').strip())
            if present and any(m in str(setting_val).lower() for m in _PLACEHOLDER_MARKERS):
                is_placeholder = True
    else:
        present = True

    prod_note = ''
    val_low = raw.lower()
    if name == 'DJANGO_ENV' and val_low not in ('prod', 'production'):
        prod_note = 'LOCAL_DEV'
    elif name == 'DEBUG' and val_low in ('true', '1', 'yes'):
        prod_note = 'LOCAL_DEV'
    elif name == 'DATABASE_URL' and (not raw or val_low.startswith('sqlite')):
        prod_note = 'LOCAL_DEV'
    elif name == 'SITE_URL' and (not raw or '127.0.0.1' in val_low or 'localhost' in val_low or val_low.startswith('http://')):
        prod_note = 'LOCAL_DEV'
    elif name == 'USE_S3_MEDIA' and not getattr(settings, 'USE_S3_MEDIA', False):
        prod_note = 'DISABLED'

    ready_for_prod = present and not is_placeholder and not prod_note
    return {
        'name': name,
        'present': present and not is_placeholder,
        'is_placeholder': is_placeholder,
        'prod_note': prod_note,
        'ready_for_prod': ready_for_prod,
    }


def evaluate_vercel_readiness() -> dict:
    """Evaluate all Vercel serverless deployment requirements without exposing secrets."""
    checks: list[VercelCheckItem] = []
    base_dir = settings.BASE_DIR

    # 1. Config & WSGI entrypoint files
    vercel_json_path = base_dir / 'vercel.json'
    if vercel_json_path.exists():
        try:
            vj = json.loads(vercel_json_path.read_text(encoding='utf-8'))
            has_wsgi_target = 'beacons_project/wsgi.py' in json.dumps(vj)
            if has_wsgi_target:
                checks.append(VercelCheckItem('VERCEL_JSON', 'PASS', 'vercel.json present and routes to beacons_project/wsgi.py.'))
            else:
                checks.append(VercelCheckItem('VERCEL_JSON', 'WARN', 'vercel.json found, verify it points to beacons_project/wsgi.py.'))
        except Exception as exc:
            checks.append(VercelCheckItem('VERCEL_JSON', 'FAIL', f'vercel.json contains invalid JSON: {exc}'))
    else:
        checks.append(VercelCheckItem('VERCEL_JSON', 'FAIL', 'vercel.json is missing at repository root.'))

    pyproject_path = base_dir / 'pyproject.toml'
    if pyproject_path.exists() and 'beacons_project.wsgi:application' in pyproject_path.read_text(encoding='utf-8'):
        checks.append(VercelCheckItem('WSGI_ENTRYPOINT', 'PASS', 'pyproject.toml pins Vercel entrypoint to beacons_project.wsgi:application.'))
    else:
        checks.append(VercelCheckItem('WSGI_ENTRYPOINT', 'WARN', 'pyproject.toml [tool.vercel] entrypoint not pinned (ASGI may take precedence).'))

    wsgi_path = base_dir / 'beacons_project' / 'wsgi.py'
    wsgi_src = wsgi_path.read_text(encoding='utf-8') if wsgi_path.exists() else ''
    if 'application =' in wsgi_src and 'app = application' in wsgi_src:
        checks.append(VercelCheckItem('WSGI_CALLABLE', 'PASS', 'beacons_project/wsgi.py exposes both `application` and `app`.'))
    else:
        checks.append(VercelCheckItem('WSGI_CALLABLE', 'WARN', 'Verify beacons_project/wsgi.py defines `application` and `app = application`.'))

    # 2. Hosts & CSRF DisallowedHost guard
    hosts = [str(h).lower() for h in getattr(settings, 'ALLOWED_HOSTS', [])]
    csrf_origins = [str(o).lower() for o in getattr(settings, 'CSRF_TRUSTED_ORIGINS', [])]
    vercel_url = os.environ.get('VERCEL_URL', '').strip()
    custom_domains = getattr(settings, 'CUSTOM_DOMAINS', []) or []

    if '.vercel.app' in hosts:
        checks.append(
            VercelCheckItem(
                'ALLOWED_HOSTS',
                'PASS',
                f"Includes .vercel.app wildcard ({len(hosts)} total host rule(s){', custom=' + ','.join(custom_domains) if custom_domains else ''}).",
            )
        )
    else:
        checks.append(
            VercelCheckItem(
                'ALLOWED_HOSTS',
                'FAIL',
                'ALLOWED_HOSTS does not contain ".vercel.app" — Vercel deployments will hit DisallowedHost.',
            )
        )

    if any('vercel.app' in o and o.startswith('https://') for o in csrf_origins):
        checks.append(VercelCheckItem('CSRF_TRUSTED_ORIGINS', 'PASS', f"Includes HTTPS Vercel origin(s): {', '.join(csrf_origins)}"))
    else:
        checks.append(
            VercelCheckItem(
                'CSRF_TRUSTED_ORIGINS',
                'FAIL',
                'CSRF_TRUSTED_ORIGINS must include https://*.vercel.app and your custom https:// domain.',
            )
        )

    if vercel_url and vercel_url.lower() not in hosts and '.vercel.app' not in hosts:
        checks.append(VercelCheckItem('VERCEL_URL_HOST', 'FAIL', f'VERCEL_URL ({vercel_url}) is not permitted by ALLOWED_HOSTS.'))

    # 3. Debug safety
    is_prod_mode = getattr(settings, 'DJANGO_ENV', 'development').lower() in ('prod', 'production')
    if settings.DEBUG:
        checks.append(
            VercelCheckItem(
                'DEBUG_MODE',
                'FAIL' if (is_prod_mode or getattr(settings, 'IS_VERCEL', False)) else 'WARN',
                'DEBUG=True right now (OK in local dev; ensure DEBUG=False and DJANGO_ENV=production on Vercel).',
            )
        )
    else:
        checks.append(VercelCheckItem('DEBUG_MODE', 'PASS', 'DEBUG=False (no debug tracebacks exposed).'))

    # 4. SECRET_KEY & FIELD_ENCRYPTION_KEY
    sk = getattr(settings, 'SECRET_KEY', '') or ''
    if not sk or any(m in sk.lower() for m in _PLACEHOLDER_MARKERS) or len(sk) < 50:
        checks.append(VercelCheckItem('SECRET_KEY', 'WARN' if not is_prod_mode else 'FAIL', 'Generate a 50+ char production SECRET_KEY via `python manage.py generate_keys`.'))
    else:
        checks.append(VercelCheckItem('SECRET_KEY', 'PASS', f'Strong SECRET_KEY configured ({len(sk)} chars).'))

    fkey = getattr(settings, 'FIELD_ENCRYPTION_KEY', '') or ''
    if not fkey or any(m in fkey.lower() for m in _PLACEHOLDER_MARKERS):
        checks.append(VercelCheckItem('FIELD_ENCRYPTION_KEY', 'WARN' if not is_prod_mode else 'FAIL', 'Set a fixed 32-byte base64 FIELD_ENCRYPTION_KEY in Vercel env vars.'))
    else:
        checks.append(VercelCheckItem('FIELD_ENCRYPTION_KEY', 'PASS', 'FIELD_ENCRYPTION_KEY is set.'))

    # 5. Static files (WhiteNoise + STATIC_ROOT)
    mw = getattr(settings, 'MIDDLEWARE', [])
    has_wn = 'whitenoise.middleware.WhiteNoiseMiddleware' in mw
    if has_wn and getattr(settings, 'STATIC_ROOT', None):
        checks.append(VercelCheckItem('STATIC_WHITENOISE', 'PASS', f'WhiteNoiseMiddleware active with STATIC_ROOT={settings.STATIC_ROOT} and STATIC_URL={settings.STATIC_URL}.'))
    else:
        checks.append(VercelCheckItem('STATIC_WHITENOISE', 'FAIL', 'Ensure WhiteNoiseMiddleware and STATIC_ROOT are configured.'))

    # 6. Hosted PostgreSQL DATABASE_URL check
    db_cfg = settings.DATABASES.get('default', {})
    engine = str(db_cfg.get('ENGINE', ''))
    if 'postgresql' in engine:
        checks.append(VercelCheckItem('POSTGRES_DATABASE', 'PASS', f'PostgreSQL active via {engine} (host={db_cfg.get("HOST") or "socket"}).'))
    elif 'sqlite3' in engine:
        checks.append(
            VercelCheckItem(
                'POSTGRES_DATABASE',
                'FAIL' if (is_prod_mode or getattr(settings, 'IS_VERCEL', False)) else 'WARN',
                'SQLite is active locally; on Vercel set DATABASE_URL to a hosted PostgreSQL DB (Neon / Supabase / Vercel Postgres) with sslmode=require.',
            )
        )
    else:
        checks.append(VercelCheckItem('POSTGRES_DATABASE', 'WARN', f'Database engine is {engine}; PostgreSQL via DATABASE_URL is recommended on Vercel.'))

    # 7. S3-compatible media storage & direct upload dependencies
    s3_on = bool(getattr(settings, 'USE_S3_MEDIA', False))
    req_path = base_dir / 'requirements.txt'
    req_txt = req_path.read_text(encoding='utf-8') if req_path.exists() else ''
    deps_in_reqs = ('django-storages' in req_txt and not any(l.strip().startswith('#') and 'django-storages' in l for l in req_txt.splitlines()))
    if not deps_in_reqs:
        checks.append(VercelCheckItem('S3_REQUIREMENTS', 'FAIL', 'Uncomment `django-storages[s3]` and `boto3` in requirements.txt for Vercel builds.'))
    else:
        checks.append(VercelCheckItem('S3_REQUIREMENTS', 'PASS', 'requirements.txt includes django-storages[s3] and boto3 for Vercel builds.'))

    if s3_on:
        missing_aws = [
            k for k in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_STORAGE_BUCKET_NAME')
            if not getattr(settings, k, '')
        ]
        if missing_aws:
            checks.append(VercelCheckItem('S3_MEDIA_STORAGE', 'FAIL', f'USE_S3_MEDIA=True but missing: {", ".join(missing_aws)}'))
        else:
            has_boto3 = importlib.util.find_spec('boto3') is not None
            note = f'S3 direct browser uploads enabled (bucket={settings.AWS_STORAGE_BUCKET_NAME}).'
            if not has_boto3:
                note += ' Note: run `pip install -r requirements.txt` if testing S3 locally.'
            checks.append(VercelCheckItem('S3_MEDIA_STORAGE', 'PASS', note))
    else:
        checks.append(
            VercelCheckItem(
                'S3_MEDIA_STORAGE',
                'FAIL' if (is_prod_mode or getattr(settings, 'IS_VERCEL', False)) else 'WARN',
                'USE_S3_MEDIA is False locally; enable USE_S3_MEDIA=True + AWS_* on Vercel so media persists and >4.5 MB files upload directly from browser.',
            )
        )

    # 8. Serverless limitations summary
    if not getattr(settings, 'CELERY_BROKER_URL', ''):
        checks.append(
            VercelCheckItem(
                'SERVERLESS_BACKGROUND',
                'WARN',
                'CELERY_BROKER_URL is unset: Vercel freezes in-process threads after HTTP response; transactional emails run synchronously, but bulk broadcasts & periodic M-Pesa/PayPal polling need external Upstash Redis + Celery worker.',
            )
        )
    else:
        checks.append(VercelCheckItem('SERVERLESS_BACKGROUND', 'PASS', 'CELERY_BROKER_URL configured for external async worker execution.'))

    # Env var matrix
    env_rows = []
    for var_name, req, category, desc in ENV_CATALOG:
        st = _env_var_status(var_name)
        if st['is_placeholder']:
            label = 'PLACEHOLDER'
        elif st['prod_note']:
            label = st['prod_note']
        elif st['present']:
            label = 'SET'
        else:
            label = 'MISSING'
        env_rows.append({
            'name': var_name,
            'required_in_prod': req,
            'category': category,
            'description': desc,
            'status': label,
            'ready_for_prod': st['ready_for_prod'],
        })

    return {'checks': checks, 'env_vars': env_rows}


class Command(BaseCommand):
    help = 'Audit Vercel serverless deployment readiness and list missing environment variables.'

    def add_arguments(self, parser):
        parser.add_argument('--strict', action='store_true', help='Fail if any WARN checks or missing required prod vars exist.')
        parser.add_argument('--json', action='store_true', dest='as_json', help='Output report as JSON.')

    def handle(self, *args, **options):
        report = evaluate_vercel_readiness()
        checks = report['checks']
        env_rows = report['env_vars']
        fail_count = sum(1 for c in checks if c.status == 'FAIL')
        warn_count = sum(1 for c in checks if c.status == 'WARN')
        pass_count = sum(1 for c in checks if c.status == 'PASS')
        missing_req = [r['name'] for r in env_rows if r['required_in_prod'] and r['status'] != 'SET']

        if options.get('as_json'):
            self.stdout.write(
                json.dumps(
                    {
                        'checks': [asdict(c) for c in checks],
                        'env_vars': env_rows,
                        'missing_required_for_vercel': missing_req,
                    },
                    indent=2,
                )
            )
        else:
            self.stdout.write('=== Beacons of Hope — Vercel Deployment Readiness Check ===')
            for c in checks:
                line = f'[{c.status}] {c.name}: {c.detail}'
                if c.status == 'FAIL':
                    self.stdout.write(self.style.ERROR(line))
                elif c.status == 'WARN':
                    self.stdout.write(self.style.WARNING(line))
                else:
                    self.stdout.write(self.style.SUCCESS(line))

            self.stdout.write('\n--- Environment Variables Checklist (Active Process + .env) ---')
            for r in env_rows:
                tag = 'REQUIRED' if r['required_in_prod'] else 'OPTIONAL'
                st = r['status']
                row_line = f'  [{st:11}] [{tag:8}] {r["name"]:24} — {r["description"]}'
                if st != 'SET' and r['required_in_prod']:
                    self.stdout.write(self.style.WARNING(row_line))
                elif st == 'SET':
                    self.stdout.write(self.style.SUCCESS(row_line))
                else:
                    self.stdout.write(row_line)

            if missing_req:
                self.stdout.write(
                    self.style.WARNING(
                        f'\nVariables needing production values in Vercel ({len(missing_req)}): '
                        + ', '.join(missing_req)
                    )
                )
            self.stdout.write(f'Summary -> PASS: {pass_count} | WARN: {warn_count} | FAIL: {fail_count}')

        if fail_count > 0 or (options.get('strict') and (warn_count > 0 or missing_req)):
            raise CommandError(
                f'Vercel check reported {fail_count} FAIL, {warn_count} WARN, {len(missing_req)} missing required vars.'
            )


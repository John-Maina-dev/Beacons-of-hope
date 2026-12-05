# Deploying Beacons of Hope Network on Vercel (Production-Safe Guide)

This guide covers the exact fixes, environment variables, database setup, S3/R2 direct browser media storage, deployment commands, and serverless limitations for running **Beacons of Hope** on Vercel without changing existing features.

---

## 1. Root Cause of `DisallowedHost` & Why It Failed on Vercel

1. **Missing `.vercel.app` & dynamic `VERCEL_URL` host matching**: Vercel routes preview and production deployments through dynamic subdomains (e.g. `beacons-of-hope-xyz.vercel.app`) exposed via `VERCEL_URL`, `VERCEL_BRANCH_URL`, and `VERCEL_PROJECT_PRODUCTION_URL`. Previously, `beacons_project/settings/prod.py` only read one env var via `_env_list('ALLOWED_HOSTS', 'DJANGO_ALLOWED_HOSTS')`, so omitting `.vercel.app` or setting only a custom domain triggered Django's `DisallowedHost` (and CSRF origin failures).
2. **Environment auto-dispatch defaulted to development**: When `DJANGO_ENV` and `DEBUG` were unset on Vercel, `beacons_project/settings/__init__.py` fell back to `dev.py` (`DEBUG=True`), exposing debug pages instead of production error handlers.
3. **Read-only serverless filesystem at import time**: Vercel packages the app into a read-only `/var/task` bundle (only `/tmp` is writable). Calling `MEDIA_ROOT.mkdir()` and opening `RotatingFileHandler` files in `BASE_DIR/logs` during module import crashed serverless cold starts.
4. **WSGI vs ASGI priority**: Because both `WSGI_APPLICATION` and `ASGI_APPLICATION` were defined, Vercel prioritized ASGI unless explicitly pinned to WSGI via `pyproject.toml` + `vercel.json`.

All four are now fixed safely in `beacons_project/settings/`, `beacons_project/wsgi.py`, `vercel.json`, and `pyproject.toml`.

---

## 2. Architecture Files Configured for Vercel

- [`vercel.json`](vercel.json): Configures Vercel's Django framework integration, sets serverless function `maxDuration` (`30s`) on `beacons_project/wsgi.py`, and rewrites requests cleanly to WSGI while allowing CDN static assets to serve at `/static/`.
- [`pyproject.toml`](pyproject.toml): Pins `[tool.vercel] entrypoint = "beacons_project.wsgi:application"` so Vercel uses WSGI reliably.
- [`beacons_project/wsgi.py`](beacons_project/wsgi.py): Exposes both standard `application` and `app = application`.
- [`.vercelignore`](.vercelignore): Keeps local `.env`, `db.sqlite3`, `backups/`, `logs/`, `media/`, and `venv/` out of serverless uploads.
- [`requirements.txt`](requirements.txt): Includes `whitenoise`, `psycopg2-binary`, `dj-database-url`, `django-storages[s3]`, and `boto3`.

---

## 3. Exact Step-by-Step Deployment Instructions

### Step 1: Provision a Hosted PostgreSQL Database
Vercel functions are stateless and read-only — **SQLite (`db.sqlite3`) cannot be used on Vercel**.
1. Create a PostgreSQL database on **Neon** (https://neon.tech), **Supabase** (Pooler URL), or **Vercel Postgres / Marketplace**.
2. Copy the **pooled** SSL connection string, e.g.:
   ```text
   postgres://USER:PASSWORD@ep-your-host-pooler.us-east-1.aws.neon.tech/neondb?sslmode=require
   ```
3. Set `DB_CONN_MAX_AGE=0` and `DB_SSL_REQUIRE=True` (these also default cleanly when `VERCEL` is detected).

### Step 2: Provision S3-Compatible Media Storage + CORS (Avoids 4.5 MB Body Limit)
Vercel serverless functions reject any request body larger than **4.5 MB**. To support unlimited high-res gallery photos, videos, Hero Slides, and large Transparency PDFs:
1. Create a bucket on **Cloudflare R2** (zero egress fees, recommended), **AWS S3**, **DigitalOcean Spaces**, or **Backblaze B2**.
2. Create an API Access Key ID & Secret Access Key with read/write (`PutObject`, `GetObject`, `DeleteObject`) permissions on that bucket.
3. Configure **CORS on the bucket** so browsers can `PUT` large files directly to S3/R2 (replace origins with your exact domain & Vercel preview domain):
   ```json
   [
     {
       "AllowedOrigins": [
         "https://beacons-of-hope.vercel.app",
         "https://beaconsofhope.org",
         "https://www.beaconsofhope.org"
       ],
       "AllowedMethods": ["GET", "HEAD", "PUT"],
       "AllowedHeaders": ["*"],
       "ExposeHeaders": ["ETag"],
       "MaxAgeSeconds": 3600
     }
   ]
   ```
   *(If you use a public R2 dev subdomain or CDN like `media.beaconsofhope.org`, set `AWS_S3_CUSTOM_DOMAIN=media.beaconsofhope.org` and `AWS_QUERYSTRING_AUTH=False`; otherwise leave `AWS_S3_CUSTOM_DOMAIN` blank and signed HTTPS URLs are generated automatically.)*

### Step 3: Set Vercel Environment Variables
In **Vercel Dashboard → Project → Settings → Environment Variables** (add to **Production** and **Preview**):

Generate fresh secrets locally first:
```bash
python manage.py generate_keys --include-callback-token
```

| Variable | Example / Value | Required |
|---|---|---|
| `DJANGO_ENV` | `production` | Yes |
| `DEBUG` | `False` | Yes |
| `SECRET_KEY` | `<output from generate_keys>` | Yes |
| `FIELD_ENCRYPTION_KEY` | `<output from generate_keys>` | Yes |
| `ALLOWED_HOSTS` | `.vercel.app,beacons-of-hope.vercel.app` | Yes |
| `CSRF_TRUSTED_ORIGINS` | `https://beacons-of-hope.vercel.app,https://*.vercel.app` | Yes |
| `CUSTOM_DOMAIN` | `beaconsofhope.org,www.beaconsofhope.org` | When custom domain added |
| `SITE_URL` | `https://beaconsofhope.org` (or `.vercel.app` URL) | Yes |
| `DATABASE_URL` | `postgres://...` (`?sslmode=require`) | Yes |
| `DB_CONN_MAX_AGE` | `0` | Recommended |
| `DB_SSL_REQUIRE` | `True` | Recommended |
| `USE_S3_MEDIA` | `True` | Yes |
| `AWS_ACCESS_KEY_ID` | `<bucket access key>` | Yes |
| `AWS_SECRET_ACCESS_KEY` | `<bucket secret>` | Yes |
| `AWS_STORAGE_BUCKET_NAME` | `bohn-media` | Yes |
| `AWS_S3_REGION_NAME` | `auto` (R2) or e.g. `af-south-1` (AWS) | Yes |
| `AWS_S3_ENDPOINT_URL` | `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` (blank for AWS) | For R2 / Spaces / B2 |
| `AWS_S3_CUSTOM_DOMAIN` | `media.beaconsofhope.org` (optional CDN domain) | Optional |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | SMTP credentials (can also be saved encrypted in Dashboard) | Recommended |
| `MPESA_*` / `PAYPAL_*` | Gateway credentials + `MPESA_CALLBACK_BASE_URL` + `MPESA_CALLBACK_SECRET` | When payments enabled |
| `REDIS_URL`, `CELERY_BROKER_URL` | Upstash `rediss://...` | Optional (for async workers) |
| `SENTRY_DSN` | `https://...@sentry.io/...` | Optional |

### Step 4: Verify Configuration with `vercel_check`
Before deploying (or after running `vercel env pull .env.vercel`):
```bash
python manage.py vercel_check
```
This checks `vercel.json`, WSGI, `ALLOWED_HOSTS`/`.vercel.app`, `CSRF_TRUSTED_ORIGINS`, `DEBUG=False`, PostgreSQL `DATABASE_URL`, WhiteNoise static setup, S3 configuration, and prints a complete `[SET]` vs `[MISSING]` variable report.

### Step 5: Push/Deploy & Run Database Migrations on Remote PostgreSQL
Vercel runs `collectstatic` automatically during build (and WhiteNoise serves static files cleanly as fallback). However, **run migrations against your PostgreSQL `DATABASE_URL` from your terminal or CI before opening traffic**:
```bash
# Point locally to your production PostgreSQL URL (use a shell session, do not commit)
# PowerShell: $env:DATABASE_URL="postgres://..."
# Bash:       export DATABASE_URL="postgres://..."

python manage.py migrate --noinput
python manage.py check_categories_integrity --strict
python manage.py seed_initial
python manage.py createsuperuser
```
*(If migrating existing data from local SQLite, export JSON first with `python manage.py dumpdata --natural-foreign --natural-primary --exclude contenttypes --exclude auth.permission -o bohn_export.json` before `migrate`, then `python manage.py loaddata bohn_export.json` into PostgreSQL.)*

Then deploy on Vercel:
```bash
git push origin main
# or with Vercel CLI:
vercel --prod
```

---

## 4. What Cannot Run Inside Vercel Serverless (& Exact Replacements)

Because Vercel Functions are ephemeral, stateless HTTP handlers (with a **4.5 MB** request body limit, read-only code directory, and frozen execution once the HTTP response finishes):

| Feature in Codebase | Why It Cannot Run in Vercel Functions | Production Replacement to Use |
|---|---|---|
| **Local SQLite (`db.sqlite3`)** | `/var/task` is read-only and `/tmp` wipes between cold starts | Hosted **PostgreSQL** (Neon, Supabase, or Vercel Postgres) via `DATABASE_URL`. |
| **Local media folder (`media/`)** | Ephemeral/read-only disk loses uploaded photos, logos, and PDFs | **Cloudflare R2, AWS S3, or DigitalOcean Spaces** (`USE_S3_MEDIA=True`). |
| **Files > 4.5 MB sent through Django POST** | Vercel platform drops request bodies > 4.5 MB with `413` | Already handled automatically: **Direct Browser Presigned PUT** (`album_manage.html` + `upload_optimizer.js` -> `/dashboard/media/s3/presign/`) uploads large photos, videos, and PDFs straight to S3/R2! |
| **In-process background threads (`ThreadPoolExecutor`)** | Vercel freezes threads as soon as the HTTP response is returned | Without external Celery, `mailer/services.py` automatically sends single transactional emails synchronously (`is_serverless_eager`) and `gallery/tasks.py` runs light variants inline. For large **Email Broadcasts**, configure **Upstash Redis (`REDIS_URL` / `CELERY_BROKER_URL`)** + an always-on Celery worker on Railway/Render/Fly.io. |
| **Celery Beat periodic schedules** (`poll_pending_mpesa_transactions`, `poll_pending_paypal_orders`, `send_monthly_recurring_reminders`) | Serverless functions have no persistent background daemon | Run `celery -A beacons_project worker` + `celery -A beacons_project beat` on a tiny **Railway / Render / Fly.io** worker connected to the same `DATABASE_URL` + Upstash `REDIS_URL`. |
| **Local disk logs (`logs/bohn.log`) & `/tmp` file cache** | Read-only `/var/task` and non-shared `/tmp` per container | Console logs stream straight to **Vercel Runtime Logs** (add `SENTRY_DSN` for alerts); set Upstash `REDIS_URL` so `django-ratelimit` and caches share across all serverless instances. |
| **`manage.py backup_db` & Dashboard JSON snapshot downloads > 4.5 MB** | Cannot persist local backups on serverless disk or run cron inside Vercel | Enable automated PostgreSQL PITR/daily snapshots in Neon/Supabase (or run `pg_dump "$DATABASE_URL"` from GitHub Actions). |


# Beacons of Hope Network (BoHN) — Production Deployment & Hosting Guide

Complete step-by-step instructions to configure `.env` and deploy the **Beacons of Hope** Django platform on an Ubuntu VPS (Docker Compose or Bare-Metal Systemd + Nginx + Let's Encrypt) as well as PaaS hosts (**Render** and **Railway**).

---

## 1. Environment Configuration Overview

Settings are split cleanly into:
- [beacons_project/settings/base.py](beacons_project/settings/base.py) — Shared core, storage, logging, Celery, and gateway defaults loaded via `django-environ`.
- [beacons_project/settings/dev.py](beacons_project/settings/dev.py) — Local development overrides (`DEBUG=True`, local SQLite, permissive local hosts).
- [beacons_project/settings/prod.py](beacons_project/settings/prod.py) — Hardened production settings (`DEBUG=False`, strict `SECRET_KEY` and `ALLOWED_HOSTS` checks, HTTPS cookies, HSTS, WhiteNoise compressed manifest static storage).

`beacons_project/settings/__init__.py` reads `.env` automatically and routes to `dev` or `prod` based on `DJANGO_ENV` (`development` vs `production`).

### Step 1A: Clone & Configure `.env`

```bash
git clone <your-repo-url> bohn
cd bohn
cp .env.example .env
```

Generate fresh cryptographic secrets (`SECRET_KEY`, `FIELD_ENCRYPTION_KEY`, and an `MPESA_CALLBACK_TOKEN`):

```bash
python manage.py generate_keys --include-callback-token
```

Paste the generated values into `.env` alongside your database, domain, email SMTP, and Safaricom Daraja credentials:
- **Core:** `DJANGO_ENV=production`, `DEBUG=False`, `SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SITE_URL`
- **Database:** `DATABASE_URL=postgres://bohn_user:STRONG_PASS@host:5432/bohn_prod`
- **Email:** `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL`
- **M-Pesa Daraja:** `MPESA_ENV=production`, `MPESA_TRANSACTION_TYPE`, `MPESA_SHORTCODE`, `MPESA_STORE_NUMBER`, `MPESA_CONSUMER_KEY`, `MPESA_CONSUMER_SECRET`, `MPESA_PASSKEY`, `MPESA_CALLBACK_BASE_URL=https://your-domain.org`, `MPESA_CALLBACK_TOKEN`
- **Security & Storage:** `SECURE_SSL_REDIRECT=True`, `FIELD_ENCRYPTION_KEY`, `MEDIA_ROOT=media`, `STATIC_ROOT=staticfiles`
- **Background Jobs:** `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`
- **Optional Gateways & Add-ons:** PayPal (`PAYPAL_*`), Africa's Talking (`AT_*`), reCAPTCHA (`RECAPTCHA_*`), `GOOGLE_ANALYTICS_ID`, `SENTRY_DSN`

> **CRITICAL:** Save a secure offline copy of `FIELD_ENCRYPTION_KEY`. All encrypted SMTP passwords and M-Pesa/PayPal keys stored in the database depend on it.

---

## 2. Option A: Docker Compose VPS Deployment (Recommended)

### Prerequisites
- Ubuntu 22.04+ / Debian 12+ VPS with Docker Engine & Docker Compose plugin installed
- DNS `A` records pointing your domain (`beaconsofhope.org` and `www.beaconsofhope.org`) to the VPS IP

### Step-by-Step Setup

1. **Create `.env` and populate production secrets:**
   ```bash
   cp .env.example .env
   nano .env
   ```
   Ensure Docker PostgreSQL credentials match `DATABASE_URL`:
   ```env
   POSTGRES_DB=bohn_prod
   POSTGRES_USER=bohn_user
   POSTGRES_PASSWORD=strong-db-password
   DATABASE_URL=postgres://bohn_user:strong-db-password@db:5432/bohn_prod
   REDIS_URL=redis://redis:6379/0
   CELERY_BROKER_URL=redis://redis:6379/0
   CELERY_RESULT_BACKEND=redis://redis:6379/1
   ```

2. **Issue Let's Encrypt TLS certificates before starting HTTPS Nginx:**
   ```bash
   sudo mkdir -p deploy/certbot/conf deploy/certbot/www
   sudo apt-get update && sudo apt-get install -y certbot
   sudo certbot certonly --standalone \
     -d beaconsofhope.org -d www.beaconsofhope.org \
     --config-dir ./deploy/certbot/conf \
     -m admin@beaconsofhope.org --agree-tos --non-interactive
   ```
   *(Update `server_name` and certificate paths inside [deploy/nginx.conf](deploy/nginx.conf) if using a different domain.)*

3. **Build and launch the full production stack (`db`, `redis`, `web`, `celery_worker`, `celery_beat`, `nginx`):**
   ```bash
   docker compose build
   docker compose up -d
   ```
   - `media_data:/app/media` persists unlimited gallery uploads and receipt artifacts across container restarts and upgrades.
   - Nginx is preconfigured with `client_max_body_size 500M;` in [deploy/nginx.conf](deploy/nginx.conf) for large photo batches and cohort videos.

4. **Run database migrations, collect static files, and initialize admin & defaults:**
   ```bash
   docker compose exec web python manage.py migrate --noinput
   docker compose exec web python manage.py collectstatic --noinput
   docker compose exec web python manage.py seed_initial
   ```
   *(If `--noinput` was used or you need another admin user later, run `docker compose exec web python manage.py createsuperuser`.)*

5. **Run environment & M-Pesa verification checks:**
   ```bash
   docker compose exec web python manage.py check_env
   docker compose exec web python manage.py mpesa_check
   docker compose exec web python manage.py check --deploy
   ```

---

## 3. Option B: Bare-Metal Ubuntu VPS (Systemd + Gunicorn + Nginx + Let's Encrypt)

1. **Install OS packages:**
   ```bash
   sudo apt-get update && sudo apt-get install -y \
     python3-venv python3-dev build-essential libpq-dev postgresql postgresql-contrib \
     redis-server nginx certbot python3-certbot-nginx
   ```

2. **Clone project & install Python dependencies:**
   ```bash
   sudo mkdir -p /var/www/bohn && sudo chown -R "$USER":"$USER" /var/www/bohn
   git clone <your-repo-url> /var/www/bohn
   cd /var/www/bohn
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip && pip install -r requirements.txt
   ```

3. **Provision PostgreSQL database:**
   ```bash
   sudo -u postgres psql -c "CREATE USER bohn_user WITH PASSWORD 'STRONG_DB_PASSWORD';"
   sudo -u postgres psql -c "CREATE DATABASE bohn_prod OWNER bohn_user;"
   ```

4. **Create `.env` using local PostgreSQL & Redis URLs:**
   ```bash
   cp .env.example .env
   python manage.py generate_keys --include-callback-token
   nano .env
   # Use host=127.0.0.1 for PostgreSQL & Redis on the same VPS:
   # DATABASE_URL=postgres://bohn_user:STRONG_DB_PASSWORD@127.0.0.1:5432/bohn_prod
   # REDIS_URL=redis://127.0.0.1:6379/0
   ```

5. **Validate environment, migrate, collect WhiteNoise static files, and create Super Admin:**
   ```bash
   python manage.py check_env
   python manage.py migrate --noinput
   python manage.py collectstatic --noinput
   python manage.py seed_initial
   ```

6. **Install Systemd services (`gunicorn`, `celery`, `celerybeat`):**
   ```bash
   sudo chown -R www-data:www-data /var/www/bohn/media /var/www/bohn/logs /var/www/bohn/staticfiles
   sudo cp deploy/gunicorn.service /etc/systemd/system/bohn-gunicorn.service
   sudo cp deploy/celery.service /etc/systemd/system/bohn-celery.service
   sudo cp deploy/celerybeat.service /etc/systemd/system/bohn-celerybeat.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now bohn-gunicorn bohn-celery bohn-celerybeat
   ```

7. **Configure Nginx & Let's Encrypt HTTPS:**
   - Copy [deploy/nginx.conf](deploy/nginx.conf) to `/etc/nginx/sites-available/bohn`, change `server web:8000;` to `server 127.0.0.1:8000;`, and point `/static/` and `/media/` to `/var/www/bohn/staticfiles/` and `/var/www/bohn/media/`.
   - Issue free TLS certificates and verify auto-renewal:
     ```bash
     sudo ln -s /etc/nginx/sites-available/bohn /etc/nginx/sites-enabled/bohn
     sudo nginx -t && sudo systemctl reload nginx
     sudo certbot --nginx -d beaconsofhope.org -d www.beaconsofhope.org
     sudo certbot renew --dry-run
     ```

---

## 4. Option C: Render / Railway PaaS Notes

This repository ships with both a root [Procfile](Procfile) and [Dockerfile](Dockerfile) for one-click cloud hosting:

- **Web Service:** Uses `Procfile` `web` (`gunicorn beacons_project.wsgi:application ...`) with WhiteNoise serving static assets automatically. Set all `.env` keys in the platform's Environment Variables dashboard (`DJANGO_ENV=production`, `DEBUG=False`, `SECRET_KEY`, `FIELD_ENCRYPTION_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SITE_URL`).
- **PostgreSQL & Redis Add-ons:** Attach managed PostgreSQL (`DATABASE_URL`) and managed Redis (`REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`). Set `DB_SSL_REQUIRE=True` if required by your cloud PostgreSQL plan.
- **Background Worker Service:** Create a Worker service running `celery -A beacons_project worker --loglevel=info --concurrency=2` and optionally a Beat service running `celery -A beacons_project beat --loglevel=info` so stuck M-Pesa transactions auto-poll after 60 seconds and monthly reminders run on schedule.
- **Persistent Media Storage (Important):** Cloud containers have ephemeral filesystems by default! Either:
  1. Mount a **Persistent Disk** at `/app/media` and set `MEDIA_ROOT=/app/media`, **OR**
  2. Set `USE_S3_MEDIA=True` with `django-storages[s3]` (uncomment in [requirements.txt](requirements.txt)) pointing to AWS S3 / Cloudflare R2 / DigitalOcean Spaces.

---

## 5. M-Pesa Callback URL Registration & Verification

1. Confirm your public domain serves valid HTTPS (Safaricom Production Daraja rejects `http://` URLs).
2. Run `mpesa_check` to inspect masked credentials, print your exact tokenized callback endpoint, and verify live Daraja OAuth token retrieval:
   ```bash
   python manage.py mpesa_check
   ```
   The printed URL takes the form:
   `https://your-domain.org/donations/mpesa/callback/<MPESA_CALLBACK_TOKEN>/`
3. STK Push sends this callback URL automatically in `CallBackURL` on every payment initiation. If you also configure C2B/Validation URLs inside the Safaricom Daraja Portal, ensure the portal app matches your ShortCode and Passkey.
4. Confirm `check_env` reports zero `[FAIL]` items:
   ```bash
   python manage.py check_env
   ```

---

## 6. Go-Live Checklist

- [ ] `python manage.py check_env` exits `0` with zero `FAIL` items.
- [ ] `python manage.py check --deploy` reports zero issues.
- [ ] `python manage.py mpesa_check` outputs `[PASS]`.
- [ ] `DEBUG=False` and `DJANGO_ENV=production` confirmed; demo seed commands (`seed_demo`) are blocked.
- [ ] HTTPS certificate active and HTTP redirects permanently (`301`) to HTTPS.
- [ ] `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, and `SITE_URL` match the live domain.
- [ ] Database backed up prior to cutover; cron/scheduled backups enabled.
- [ ] **Admin Dashboard -> Email & SMTP** tested with **Send Test Email** + domain SPF/DKIM/DMARC DNS records published.
- [ ] **KES 10 Live M-Pesa Verification:** Donate KES 10 via `/donate/`, enter PIN on handset, confirm automatic redirect to `/donations/receipt/<REF>/`, sequential `RCT-YYYY-00001` number, PDF download, and donor confirmation email.
- [ ] **PayPal Webhooks (if enabled):** Webhook endpoint registered cleanly in PayPal Developer Dashboard with Webhook ID saved.

---

## 7. Backup & Disaster Restore Guide

### Automated Daily Backups

Install [deploy/backup_cron.sh](deploy/backup_cron.sh) in `crontab -e` (runs daily at 02:15):

```cron
15 2 * * * /var/www/bohn/deploy/backup_cron.sh >> /var/www/bohn/logs/backup.log 2>&1
```

Manual backup anytime (PostgreSQL `pg_dump` or SQLite copy + portable JSON snapshot + `media/` archive, pruning files older than 14 days):

```bash
python manage.py backup_db --output-dir ./backups --retention-days 14
```

On Docker Compose:

```bash
docker compose exec web python manage.py backup_db --output-dir /app/backups --retention-days 14
```

### Step-by-Step Restore

1. **Restore `.env` first** (especially `SECRET_KEY` and `FIELD_ENCRYPTION_KEY`, otherwise encrypted API secrets cannot decrypt).
2. **Restore PostgreSQL database:**
   ```bash
   psql "$DATABASE_URL" < backups/bohn_postgres_YYYYMMDD_HHMMSS.sql
   ```
   *(Or for SQLite locally: copy `backups/bohn_sqlite_YYYYMMDD_HHMMSS.sqlite3` back to `db.sqlite3`.)*
3. **Restore uploaded media files:**
   ```bash
   tar -xzf backups/bohn_media_YYYYMMDD_HHMMSS.tar.gz -C /var/www/bohn/
   ```
4. **Verify health:**
   ```bash
   python manage.py check_env
   python manage.py check
   ```

---

## 8. Performance Architecture: SQLite WAL (Dev) → PostgreSQL & Background Workers (Production)

### Local Development (SQLite Hardening)
- `beacons_project/settings/base.py` automatically configures SQLite with:
  - `PRAGMA journal_mode=WAL;` (concurrent reads during writes)
  - `PRAGMA synchronous=NORMAL;`
  - `PRAGMA busy_timeout=30000;` + `timeout: 30` + `transaction_mode: IMMEDIATE`
- Keep your local project folder **outside OneDrive / Dropbox / Google Drive** (e.g., `C:\dev\beacons-of-hope`) and exclude `db.sqlite3*`, `media/`, and `__pycache__/` from cloud sync & real-time antivirus scanning to prevent file-locking delays.
- Local Django cache defaults to your OS temp directory (`%TEMP%/bohn_django_cache`, override via `DJANGO_CACHE_DIR`), avoiding sync storms.

### Moving from SQLite to PostgreSQL for Production
1. Export existing data from SQLite cleanly (excluding auto-generated contenttypes/permissions):
   ```bash
   python manage.py dumpdata --natural-foreign --natural-primary --exclude contenttypes --exclude auth.permission --indent 2 -o bohn_data_export.json
   ```
2. Provision PostgreSQL and set `DATABASE_URL` in `.env` (persistent connections enabled via `DB_CONN_MAX_AGE=600`):
   ```env
   DATABASE_URL=postgres://bohn_user:STRONG_PASS@127.0.0.1:5432/bohn_prod
   DB_CONN_MAX_AGE=600
   ```
3. Apply migrations and import data into PostgreSQL:
   ```bash
   python manage.py migrate
   python manage.py loaddata bohn_data_export.json
   python manage.py optimize_existing_media --dry-run
   python manage.py optimize_existing_media --apply
   ```
4. Enable **Redis + Celery** so responsive WebP image variants and outgoing emails run out-of-process without blocking web workers:
   ```env
   REDIS_URL=redis://127.0.0.1:6379/0
   CELERY_BROKER_URL=redis://127.0.0.1:6379/0
   CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
   ```
   ```bash
   celery -A beacons_project worker -l info --concurrency=2
   ```
5. Static & media caching:
   - Production uses `WhiteNoise` (`CompressedManifestStaticFilesStorage`, `WHITENOISE_MAX_AGE=31536000`) for gzip/brotli compressed, version-hashed static files.
   - Serve `/media/` directly from Nginx (with `expires 30d; add_header Cache-Control "public, max-age=2592000";`) or S3/Cloudflare R2 (`USE_S3_MEDIA=True`).



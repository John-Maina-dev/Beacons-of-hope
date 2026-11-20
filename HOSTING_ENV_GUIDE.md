# Beacons of Hope Network (BoHN) — Hosting & `.env` Configuration Guide

This guide explains every environment variable in `.env`, where to obtain each value, the **exact order** to fill them in on your production host, and the deployment commands to run afterward.

---

## 1. Quick-Start Order on Your Host

Fill in your `.env` file in this exact order so each layer can be verified before the next:

1. **Step 1 — Core & Domain (`DJANGO_ENV`, `DEBUG`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SITE_URL`)**
2. **Step 2 — Cryptographic Keys (`SECRET_KEY`, `FIELD_ENCRYPTION_KEY`)**
   - Generate both keys in one command:
     ```bash
     python manage.py generate_keys --include-callback-token
     ```
3. **Step 3 — Database (`DATABASE_URL` or `DB_ENGINE` / `DB_NAME` / `DB_USER` / `DB_PASSWORD` / `DB_HOST` / `DB_PORT`)**
   - Fill in your PostgreSQL or MySQL credentials first so `python manage.py migrate` and encrypted DB settings work.
4. **Step 4 — Security & Storage (`SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `STATIC_ROOT`, `MEDIA_ROOT`)**
5. **Step 5 — Email / SMTP (`EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`, `ADMIN_EMAIL`)**
   - Can also be configured or overridden live in **Dashboard → Mailer & SMTP**.
6. **Step 6 — Safaricom M-Pesa Daraja (`MPESA_ENV`, `MPESA_SHORTCODE`, `MPESA_CONSUMER_KEY`, `MPESA_CONSUMER_SECRET`, `MPESA_PASSKEY`, `MPESA_CALLBACK_BASE_URL`, `MPESA_CALLBACK_SECRET`)**
   - Can also be configured or overridden live in **Dashboard → Payment & SMS APIs**.
7. **Step 7 — Optional Background Workers & Integrations (`REDIS_URL`, `PAYPAL_*`, `RECAPTCHA_*`, `GOOGLE_ANALYTICS_ID`)**

---

## 2. Variable-by-Variable Reference

### A. Core Settings
| Variable | Meaning | Where to Get It / Production Example |
| :--- | :--- | :--- |
| `DJANGO_ENV` | Selects `dev.py` (`development`) or `prod.py` (`production`). | Set `production` on your live server. |
| `DEBUG` | Django debug mode. Must be `False` in production. | `False` |
| `SECRET_KEY` | 50+ character cryptographic signing key for sessions and tokens. | Run `python manage.py generate_keys` |
| `ALLOWED_HOSTS` | Comma-separated domain names served by this app. | `beaconsofhope.org,www.beaconsofhope.org` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated `https://` origins allowed for POST requests. | `https://beaconsofhope.org,https://www.beaconsofhope.org` |
| `SITE_URL` | Canonical public URL (no trailing slash) used in links and receipts. | `https://beaconsofhope.org` |
| `TIME_ZONE` | Server timezone for cohorts, logs, and schedules. | `Africa/Nairobi` |

### B. Database Configuration
You can configure the database using **either** `DATABASE_URL` **or** the individual `DB_*` variables:

- **Option 1 (`DATABASE_URL`)**:
  - **PostgreSQL (recommended for production)**:
    ```ini
    DATABASE_URL=postgres://bohn_user:StrongPasswordHere@127.0.0.1:5432/bohn_prod
    ```
  - **MySQL / MariaDB**:
    ```ini
    DATABASE_URL=mysql://bohn_user:StrongPasswordHere@127.0.0.1:3306/bohn_prod
    ```
  - **SQLite (local development only)**:
    ```ini
    DATABASE_URL=sqlite:///db.sqlite3
    ```
- **Option 2 (Separate `DB_*` variables — leave `DATABASE_URL=` blank)**:
  ```ini
  DATABASE_URL=
  DB_ENGINE=postgresql
  DB_NAME=bohn_prod
  DB_USER=bohn_user
  DB_PASSWORD=StrongPasswordHere
  DB_HOST=127.0.0.1
  DB_PORT=5432
  ```

### C. Security & Encryption
| Variable | Meaning | Production Value |
| :--- | :--- | :--- |
| `FIELD_ENCRYPTION_KEY` | 32-byte URL-safe base64 Fernet key that encrypts SMTP & M-Pesa secrets in the database. | Run `python manage.py generate_keys` |
| `SECURE_SSL_REDIRECT` | Redirects all `http://` requests to `https://`. | `True` |
| `SESSION_COOKIE_SECURE` | Sends session cookies only over HTTPS. | `True` |
| `CSRF_COOKIE_SECURE` | Sends CSRF cookies only over HTTPS. | `True` |
| `SECURE_HSTS_SECONDS` | HTTP Strict Transport Security max-age in seconds. | `31536000` (1 year) |

### D. Email / SMTP
| Variable | Meaning | Where to Get It |
| :--- | :--- | :--- |
| `EMAIL_BACKEND` | Custom backend that checks Dashboard DB config first, then `.env`. | `mailer.backend.DatabaseConfiguredEmailBackend` |
| `EMAIL_HOST` | SMTP server hostname. | Gmail: `smtp.gmail.com` • Brevo: `smtp-relay.brevo.com` |
| `EMAIL_PORT` | SMTP port (`587` for STARTTLS, `465` for SSL). | `587` |
| `EMAIL_HOST_USER` | SMTP login username / email address. | Your Gmail address or Brevo/SendGrid SMTP login |
| `EMAIL_HOST_PASSWORD` | SMTP password or 16-character Gmail App Password. | Google Account → Security → 2-Step Verification → App Passwords |
| `EMAIL_USE_TLS` | Enable STARTTLS encryption on port 587. | `True` |
| `EMAIL_USE_SSL` | Enable implicit SSL on port 465. | `False` |
| `DEFAULT_FROM_EMAIL` | Sender name and address shown to recipients. | `Beacons of Hope <noreply@beaconsofhope.org>` |
| `SERVER_EMAIL` | Sender address for system error alerts. | `alerts@beaconsofhope.org` |
| `ADMIN_EMAIL` | Recipient address for critical server notifications. | `admin@beaconsofhope.org` |

### E. Safaricom M-Pesa Daraja (STK Push)
| Variable | Meaning | Where to Get It |
| :--- | :--- | :--- |
| `MPESA_ENV` | `sandbox` for testing or `production` for live payments. | Safaricom Developer Portal (`developer.safaricom.co.ke`) |
| `MPESA_TRANSACTION_TYPE` | `CustomerPayBillOnline` (PayBill) or `CustomerBuyGoodsOnline` (Till). | Match your Safaricom Lipa Na M-Pesa shortcode type |
| `MPESA_SHORTCODE` | Business Shortcode (`174379` in sandbox, or your live PayBill/Till). | Safaricom Daraja Portal / M-Pesa Org Portal |
| `MPESA_CONSUMER_KEY` | Daraja App Consumer Key. | Daraja Portal → My Apps |
| `MPESA_CONSUMER_SECRET` | Daraja App Consumer Secret. | Daraja Portal → My Apps |
| `MPESA_PASSKEY` | Lipa Na M-Pesa Online Passkey. | Daraja Simulator (sandbox) or Safaricom Go-Live email (prod) |
| `MPESA_CALLBACK_BASE_URL` | Public `https://` domain where Daraja posts payment results. | `https://beaconsofhope.org` |
| `MPESA_CALLBACK_SECRET` | Secret token verified on every incoming callback. | Run `python manage.py generate_keys --include-callback-token` |

### F. Static/Media Files, Background Jobs & Server Runtime
| Variable | Meaning | Default / Example |
| :--- | :--- | :--- |
| `STATIC_URL` / `STATIC_ROOT` | URL prefix and folder where `collectstatic` writes assets. | `/static/` and `staticfiles` |
| `MEDIA_URL` / `MEDIA_ROOT` | URL prefix and folder where uploaded logos, program photos & gallery albums are stored. | `/media/` and `media` |
| `DATA_UPLOAD_MAX_MEMORY_SIZE` | Maximum upload payload size in bytes. | `524288000` (500 MB) |
| `REDIS_URL` / `CACHE_URL` | Redis connection URL for caching and Celery background jobs. | `redis://127.0.0.1:6379/0` |
| `CELERY_BROKER_URL` | Broker URL for Celery worker/beat. | `redis://127.0.0.1:6379/0` |
| `GUNICORN_WORKERS` / `PORT` | Worker count and port for Gunicorn/Docker. | `GUNICORN_WORKERS=3`, `PORT=8000` |

---

## 3. Commands to Run After Filling In `.env`

Run these commands in order on your server:

```bash
# 1. Verify all environment variables, secrets, and database connectivity
python manage.py check_env

# 2. Apply all database migrations
python manage.py migrate --noinput

# 3. Collect static files for Nginx / WhiteNoise
python manage.py collectstatic --noinput

# 4. Create your initial Super Admin account (interactive)
python manage.py createsuperuser

# 5. Run Django's system check
python manage.py check

# 6. Verify M-Pesa Daraja configuration (optional)
python manage.py mpesa_check
```


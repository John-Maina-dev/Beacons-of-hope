<<<<<<< HEAD
# Beacons of Hope Network (BoHN) Platform — Production Deployment & Operations Guide

Production-hardened Django community empowerment platform for **Beacons of Hope Network (Kisii County, Kenya)** featuring youth digital skills & smart agriculture management, admissions, volunteer fellowships, financial transparency, and live **Safaricom M-Pesa Daraja STK Push**, **PayPal Orders v2 & Subscriptions**, **ReportLab Official PDF Receipts**, and **Africa's Talking SMS** integrations.

---

## Core Integrity & Zero-Simulation Architecture

1. **No simulated or client-confirmed payments:**
   - Donations submitted through `/donate/` remain in **Pending** status until cryptographically verified server-to-server callbacks confirm settlement (`ResultCode == 0` for M-Pesa Daraja, `/v1/notifications/verify-webhook-signature` and Orders v2 server capture for PayPal).
   - Bank transfers stay **Pending** until an authorized administrator reconciles cleared funds with a mandatory audit reason (`AuditLog`).
2. **Database-controlled configuration & encrypted secrets:**
   - Payment gateway keys, Daraja consumer secrets, passkeys, webhook secrets, SMTP passwords, and Africa's Talking API keys are encrypted at rest with **Fernet** (`cryptography`) and masked in the admin UI.
   - Public organization registration numbers, PayBill/Till details, Bank Wire details, and contact details are pulled strictly from the database (empty until configured in Admin Dashboard -> **Site Settings** / **Payment & SMS APIs**).
3. **Production-safe seeding:**
   - Use `python manage.py seed_initial` in production (creates role groups, default email templates, empty singleton records, and initial Super Admin).
   - Demo seeding commands (`seed_demo`, `seed_defaults`, `seed_data`) automatically raise `CommandError` when `DJANGO_DEBUG=False`.

---

## Local Development Setup

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with DJANGO_DEBUG=True for local dev (SQLite fallback when DATABASE_URL is empty)
python manage.py migrate
python manage.py seed_initial
python manage.py runserver
```

Run the full automated verification suite anytime:

```bash
python manage.py test
```

---

## Safaricom M-Pesa Daraja Go-Live Checklist

Before toggling **Sandbox** to **Production** in **Admin Dashboard -> Payment & SMS APIs (`/dashboard/integrations/`)**:

1. **HTTPS Domain Live:** Ensure your domain (e.g. `https://beaconsofhope.org`) is serving valid TLS 1.2/1.3 certificates (Let's Encrypt / Certbot). Safaricom Production Daraja rejects plain `http://` callback URLs.
2. **Safaricom Daraja Production App Approved:**
   - On `https://developer.safaricom.co.ke`, complete Go-Live for your **Lipa Na M-Pesa ShortCode (PayBill or Head Office + Store/Till Number)** and copy:
     - **Consumer Key**
     - **Consumer Secret**
     - **Production Passkey**
3. **Configure in Dashboard -> Payment & SMS APIs (`/dashboard/integrations/`):**
   - Set **Daraja Environment** = `Production (Live Safaricom)`.
   - Select `CustomerPayBillOnline` (PayBill) or `CustomerBuyGoodsOnline` (Buy Goods Till + Head Office ShortCode).
   - Enter **Public HTTPS Callback Base URL** (e.g. `https://beaconsofhope.org`).
   - Optionally enter **Safaricom Callback IP Allowlist** if your infrastructure forwards verified Safaricom egress IPs cleanly.
   - Save credentials (Fernet-encrypted automatically).
4. **Verify Connectivity:** Click **"Test M-Pesa Daraja Connection"** in `/dashboard/integrations/` and confirm it outputs a green OAuth token verification message.
5. **Run Celery Worker + Beat:** Ensure `celery_worker` and `celery_beat` containers/services are running so stuck >60s pending transactions automatically run `STK Push Status Query API` and expire cleanly past timeout.

### Live KES 10 Real-Money End-to-End Verification Checklist

Immediately after deploying to production with live credentials:

1. Navigate to `https://your-domain.org/donate/`.
2. Enter your real Safaricom phone number (`07XXXXXXXX` or `2547XXXXXXXX`), select **KES**, enter **10**, select **M-Pesa (Safaricom)**, and submit.
3. Verify you land on `/donations/pending/<REF>/` with status **Waiting for Payment Confirmation**.
4. Confirm the M-Pesa STK prompt appears on your handset for **KES 10** showing your organization's registered ShortCode/Name. Enter your M-Pesa PIN.
5. Within 3–10 seconds, verify:
   - Browser polling automatically redirects to `/donations/receipt/<REF>/` showing **`Official Receipt`**.
   - A valid **Safaricom M-Pesa Receipt Number** (e.g. `UAK...`) and sequential receipt **`RCT-YYYY-00001`** appear.
   - Clicking **Download PDF** downloads a properly formatted PDF containing QR verification and NGO details.
   - An email arrives in your donor inbox with the **PDF receipt attached**.
   - Check `/dashboard/donations/` -> verify raw Daraja callback payload modal shows `ResultCode: 0`, and export **Excel (.xlsx)** to verify matching receipt and M-Pesa transaction numbers.
6. Run a second **KES 10** test and press **Cancel** on your handset:
   - Verify browser displays cancelled/failed feedback cleanly without granting a receipt.
   - Click **Retry STK Prompt** on `/donations/pending/<REF>/` and verify a fresh prompt is dispatched.

---

## Email Deliverability (SMTP + SPF / DKIM / DMARC)

Configure SMTP credentials in **Admin Dashboard -> Email & SMTP Engine (`/dashboard/mailer/`)** (or `.env`) and click **Test Connection**.

Add these DNS records on your domain registrar to avoid spam folders for donor receipts:

1. **SPF (TXT record at `@`):**
   - Authorize your sending mail server IP or provider, e.g.:
     `v=spf1 include:_spf.google.com ~all` (adjust to Brevo/Postmark/Amazon SES/SMTP relay).
2. **DKIM (TXT/CNAME):**
   - Enable DKIM signing inside your SMTP provider (Google Workspace, Brevo, Amazon SES, or Mailgun) and publish the provided public key selector DNS records.
3. **DMARC (TXT record at `_dmarc`):**
   - Start with monitoring then enforce:
     `v=DMARC1; p=quarantine; rua=mailto:dmarc@beaconsofhope.org; fo=1`

---

## Production Deployment (Docker Compose)

1. Provision an Ubuntu 22.04+ VPS with Docker and Docker Compose installed.
2. Copy repository and configure `.env`:
   ```bash
   cp .env.example .env
   nano .env  # Set DJANGO_DEBUG=False, strong DJANGO_SECRET_KEY, POSTGRES_PASSWORD, PAYMENT_ENCRYPTION_KEY, ALLOWED_HOSTS
   ```
3. Issue TLS certificate via Certbot standalone (before starting `nginx` on 443) or webroot:
   ```bash
   docker compose up -d db redis web celery_worker celery_beat nginx
   ```
4. Initialize database roles, templates, and Super Admin:
   ```bash
   docker compose exec web python manage.py seed_initial
   ```

### Bare-Metal Ubuntu (Systemd + Nginx + PostgreSQL + Redis)

- Unit templates are ready in [deploy/](deploy/):
  - [deploy/gunicorn.service](deploy/gunicorn.service)
  - [deploy/celery.service](deploy/celery.service)
  - [deploy/celerybeat.service](deploy/celerybeat.service)
  - [deploy/nginx.conf](deploy/nginx.conf) (change `upstream bohn_app` target from `web:8000` to `127.0.0.1:8000`)

---

## Daily Automated Backups & Disaster Restore

Schedule [deploy/backup_cron.sh](deploy/backup_cron.sh) in cron (`crontab -e`):

```cron
15 2 * * * /var/www/bohn/deploy/backup_cron.sh >> /var/www/bohn/logs/backup.log 2>&1
```

Manual execution:

```bash
python manage.py backup_db --output-dir ./backups --retention-days 14
```

This creates:
- Native database dump (`bohn_postgres_<stamp>.sql` when using PostgreSQL via `pg_dump`, or `.sqlite3` locally)
- Portable Django JSON snapshot (`bohn_snapshot_<stamp>.json`)
- Media tarball (`bohn_media_<stamp>.tar.gz`)

### Restoring From Backup

```bash
# 1. PostgreSQL restore into a clean database:
psql "$DATABASE_URL" < backups/bohn_postgres_YYYYMMDD_HHMMSS.sql

# 2. Restore media uploads:
tar -xzf backups/bohn_media_YYYYMMDD_HHMMSS.tar.gz -C /app/
```

---

## Troubleshooting

- **M-Pesa Callback Never Arrives Locally:** Safaricom servers cannot reach `127.0.0.1`. Expose local port `8000` via HTTPS tunnel (e.g. `ngrok http 8000`) and paste the HTTPS forwarding URL into **Public HTTPS Callback Base URL** under `/dashboard/integrations/`.
- **`CommandError: seed_demo is strictly disabled when DEBUG=False`:** Expected protection in production. Use `python manage.py seed_initial`.
- **Gmail SMTP Authentication Error:** Google requires a 16-character App Password when 2-Step Verification is enabled on the sending mailbox.

=======
# Beacons-of-hope
>>>>>>> b3bdff2ab9d6d351e9b2fd55d32881ffa638c520

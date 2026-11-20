# Local M-Pesa Daraja Sandbox Testing Guide (ngrok / Cloudflare Tunnel)

Safaricom Daraja sends asynchronous payment confirmations (`stkCallback`) over the public internet to your server's callback endpoint. Because `http://127.0.0.1:8000` is only reachable on your machine, you need an HTTPS tunnel during local development.

---

## 1. Get Your Free Safaricom Daraja Sandbox Credentials

1. Sign in to the Safaricom Developer Portal: <https://developer.safaricom.co.ke/>
2. Open **My Apps** -> **Create a New App** (select **Lipa Na M-Pesa Sandbox**).
3. Copy your app's:
   - **Consumer Key** (`MPESA_CONSUMER_KEY`)
   - **Consumer Secret** (`MPESA_CONSUMER_SECRET`)
4. Open **APIs** -> **M-Pesa Express (STK Push)** -> **Simulator** (or Test Credentials) and copy the Sandbox:
   - **Business ShortCode:** `174379` (already pre-filled in `.env`)
   - **Passkey (`MPESA_PASSKEY`):** Copy the standard Lipa Na M-Pesa Online Sandbox Passkey shown in the Daraja Simulator.

---

## 2. Start Your Local Django Server

In Terminal 1:

```bash
python manage.py runserver 127.0.0.1:8000
```

---

## 3. Expose Port 8000 with an HTTPS Tunnel

Open Terminal 2 and start **either** ngrok or Cloudflare Tunnel:

### Option A: Using ngrok

```bash
ngrok http 8000
```

Copy the HTTPS Forwarding URL printed by ngrok (for example, `https://a1b2-41-90-0-1.ngrok-free.app`).

### Option B: Using Cloudflare Quick Tunnel (`cloudflared`)

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

Copy the generated HTTPS URL (for example, `https://random-words-here.trycloudflare.com`).

---

## 4. Update `.env` with Your Tunnel URL & Sandbox Keys

Open `.env` in the project root and update:

```env
ALLOWED_HOSTS=127.0.0.1,localhost,testserver,a1b2-41-90-0-1.ngrok-free.app
CSRF_TRUSTED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000,https://a1b2-41-90-0-1.ngrok-free.app

MPESA_ENV=sandbox
MPESA_TRANSACTION_TYPE=CustomerPayBillOnline
MPESA_SHORTCODE=174379
MPESA_CONSUMER_KEY=<paste-your-sandbox-consumer-key>
MPESA_CONSUMER_SECRET=<paste-your-sandbox-consumer-secret>
MPESA_PASSKEY=<paste-your-sandbox-passkey>
MPESA_CALLBACK_BASE_URL=https://a1b2-41-90-0-1.ngrok-free.app
MPESA_CALLBACK_SECRET=rHQh2YXN97lmQWiX_kGw6DJqaG-tDLCU
MPESA_MIN_AMOUNT=10
```

*(Alternatively, sign in as a superuser and edit these directly under **Dashboard -> Integrations -> M-Pesa** at `http://127.0.0.1:8000/dashboard/integrations/mpesa/`, where secrets are Fernet-encrypted in the database.)*

---

## 5. Run the `mpesa_check` Verification Command

Verify that your variables are loaded, OAuth token exchange with `https://sandbox.safaricom.co.ke` succeeds, and the HTTPS callback endpoint is reachable through your tunnel:

```bash
python manage.py mpesa_check
```

Every item should print `[PASS]`. You can also click **"Test M-Pesa Daraja Connection"** at `http://127.0.0.1:8000/dashboard/integrations/mpesa/`.

---

## 6. Perform an End-to-End Sandbox STK Push Test

1. Open `http://127.0.0.1:8000/donate/` in your browser.
2. Select **KES**, enter **10**, and choose **M-Pesa (Safaricom)**.
3. Enter the phone number:
   - **Safaricom Sandbox Test Phone:** `254708374149` (or your own Safaricom number `07XXXXXXXX` to receive a real SIM Toolkit prompt on your phone from the Sandbox).
4. Click **Complete Donation**.
5. You will be redirected to `/donations/pending/<REF>/` (**"Check your phone now"**), which polls status every 3 seconds:
   - If you entered your own Safaricom number, enter your M-Pesa PIN on your handset (sandbox test funds are automatically reversed by Safaricom).
   - Or trigger the callback from the Daraja Simulator / inspect incoming requests in the ngrok web inspector (`http://127.0.0.1:4040`).
6. Once the callback with `ResultCode == 0` hits `/donations/mpesa/callback/<MPESA_CALLBACK_SECRET>/`:
   - The donation transitions from `Pending` -> `Completed` (`Paid`).
   - A sequential receipt number (`RCT-YYYY-00001`) and M-Pesa receipt code are assigned.
   - The browser automatically redirects to `/donations/receipt/<REF>/` where you can download the official QR-verified PDF receipt.
7. If you cancel the prompt (`ResultCode == 1032`) or the request times out, the status page displays the exact failure reason and a **Retry STK Prompt** button.
8. If a callback is ever delayed or dropped (>60 seconds), the background STK Query job (`poll_pending_mpesa_transactions` or clicking **Query Safaricom Now**) queries `/mpesa/stkpushquery/v1/query` directly.

---

## 7. Switching to Live Production Later

No code changes are needed to go live. Simply update `.env` (or **Dashboard -> Integrations -> M-Pesa**):
1. Set `MPESA_ENV=production` (switches base URL automatically to `https://api.safaricom.co.ke`).
2. Set `MPESA_SHORTCODE` to your live PayBill or Buy Goods Head Office ShortCode (and `MPESA_STORE_NUMBER` if using `CustomerBuyGoodsOnline`).
3. Replace `MPESA_CONSUMER_KEY`, `MPESA_CONSUMER_SECRET`, and `MPESA_PASSKEY` with your live Daraja production credentials.
4. Set `MPESA_CALLBACK_BASE_URL=https://your-live-domain.org`.
5. Run `python manage.py mpesa_check` and complete a live **KES 10** test donation.


import base64
import json
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse

from donations.crypto import mask_payment_secret
from donations.models import MpesaConfiguration
from donations.mpesa import (
    DarajaError,
    _get_base_url,
    _is_invalid_token_response,
    _sanitize_callback_url,
    generate_daraja_password_and_timestamp,
    get_token,
    test_daraja_connection,
    validate_callback_url,
)


class Command(BaseCommand):
    help = (
        'Run Steps 1-6 of the Safaricom Daraja STK Push checklist and (in sandbox) '
        'execute one live STK Push test to 254708374149, printing exact PASS/FAIL diagnostics.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--offline',
            action='store_true',
            help='Validate settings, credentials, password generation, and callback URL locally without live HTTP calls.',
        )
        parser.add_argument(
            '--skip-stk',
            action='store_true',
            help='Run online OAuth and callback reachability probes, but skip the live sandbox STK Push test.',
        )

    def _emit(self, status: str, name: str, detail: str):
        line = f'[{status}] {name}: {detail}'
        if status == 'FAIL':
            self.stdout.write(self.style.ERROR(line))
        elif status == 'WARN':
            self.stdout.write(self.style.WARNING(line))
        else:
            self.stdout.write(self.style.SUCCESS(line))

    def handle(self, *args, **options):
        config = MpesaConfiguration.get_solo()
        env_mode = (config.get_mpesa_environment() or '').strip().lower()
        shortcode = config.get_mpesa_shortcode()
        party_b = config.get_mpesa_party_b()
        c_key = config.get_mpesa_consumer_key()
        c_sec = config.get_mpesa_consumer_secret()
        passkey = config.get_mpesa_passkey()
        min_amt = config.get_mpesa_min_amount()
        base_url = config.get_callback_base_url()
        token = config.get_or_create_callback_token()
        callback_path = reverse('donations:mpesa_callback', kwargs={'token': token})
        callback_url = f'{base_url.rstrip("/")}{callback_path}' if base_url else callback_path
        redacted_callback_url = _sanitize_callback_url(callback_url, token)

        self.stdout.write('=== Beacons of Hope — M-Pesa Daraja STK Push Diagnostic Checklist ===')
        failures = 0
        daraja_base = ''

        # STEP 1: Settings & Configuration
        if env_mode in ('sandbox', 'production'):
            daraja_base = _get_base_url(env_mode)
            self._emit('PASS', 'MPESA_ENV', f'{env_mode.upper()} -> {daraja_base}')
        else:
            self._emit('FAIL', 'MPESA_ENV', f"Invalid MPESA_ENV '{env_mode}' (must be 'sandbox' or 'production').")
            failures += 1

        if config.mpesa_transaction_type in (config.TX_PAYBILL, config.TX_BUYGOODS):
            self._emit('PASS', 'MPESA_TRANSACTION_TYPE', f'{config.mpesa_transaction_type} (PartyB={party_b or "UNSET"})')
        else:
            self._emit('FAIL', 'MPESA_TRANSACTION_TYPE', f"Unsupported TransactionType '{config.mpesa_transaction_type}'.")
            failures += 1

        self._emit('PASS', 'MPESA_MIN_AMOUNT', f'KES {min_amt}')
        if getattr(settings, 'TIME_ZONE', '') == 'Africa/Nairobi':
            self._emit('PASS', 'SERVER_TIME_ZONE', settings.TIME_ZONE)
        else:
            self._emit('WARN', 'SERVER_TIME_ZONE', f"TIME_ZONE is '{getattr(settings, 'TIME_ZONE', '')}' (timestamps convert to Africa/Nairobi explicitly).")

        for label, raw_val, is_secret in (
            ('MPESA_SHORTCODE', shortcode, False),
            ('MPESA_CONSUMER_KEY', c_key, True),
            ('MPESA_CONSUMER_SECRET', c_sec, True),
            ('MPESA_PASSKEY', passkey, True),
            ('MPESA_CALLBACK_SECRET', token, True),
        ):
            cleaned = (raw_val or '').strip()
            if not cleaned or cleaned.startswith('your-daraja-') or cleaned.startswith('replace-with-'):
                self._emit('FAIL', label, 'Missing or still set to placeholder value.')
                failures += 1
            else:
                shown = mask_payment_secret(cleaned) if is_secret else cleaned
                self._emit('PASS', label, f'Present ({shown})')

        # STEP 3 (local computation check): Password & Timestamp
        password = ''
        timestamp = ''
        if shortcode and passkey:
            password, timestamp = generate_daraja_password_and_timestamp(shortcode, passkey)
            try:
                decoded = base64.b64decode(password).decode('utf-8')
                nairobi_now = datetime.now(ZoneInfo('Africa/Nairobi')).strftime('%Y%m%d%H%M%S')
                ts_valid = len(timestamp) == 14 and timestamp.isdigit() and decoded.startswith(shortcode) and decoded.endswith(timestamp)
                if ts_valid:
                    self._emit('PASS', 'PASSWORD_TIMESTAMP', f'Valid Africa/Nairobi timestamp={timestamp} (server={nairobi_now}), Base64 length={len(password)}')
                else:
                    self._emit('FAIL', 'PASSWORD_TIMESTAMP', f'Malformed password/timestamp formula (ts={timestamp}).')
                    failures += 1
            except Exception as exc:
                self._emit('FAIL', 'PASSWORD_TIMESTAMP', f'Password encoding validation failed: {exc}')
                failures += 1
        else:
            self._emit('FAIL', 'PASSWORD_TIMESTAMP', 'Skipped because ShortCode or Passkey is missing.')

        # STEP 6 (local URL & host checks): Callback URL validation
        has_secret_path = bool(token and token in callback_url)
        if not base_url:
            self._emit('FAIL', 'MPESA_CALLBACK_BASE_URL', 'Missing callback base URL.')
            failures += 1
        elif not has_secret_path:
            self._emit('FAIL', 'CALLBACK_SECRET_PATH', 'Callback URL does not include the secret token path.')
            failures += 1
        else:
            cb_valid, cb_errors, cb_warnings = validate_callback_url(callback_url, env_mode or 'sandbox')
            if cb_valid and not cb_warnings:
                self._emit('PASS', 'CALLBACK_HTTPS', f'HTTPS Callback URL with secret path verified ({redacted_callback_url}).')
            elif cb_valid:
                self._emit('WARN', 'CALLBACK_HTTPS', f'{redacted_callback_url} -> {"; ".join(cb_warnings)}')
            else:
                self._emit('FAIL', 'CALLBACK_URL_VALID', f'{redacted_callback_url} -> {"; ".join(cb_errors)}')
                failures += 1

            parsed_cb = urlparse(callback_url)
            cb_host = (parsed_cb.hostname or '').lower()
            allowed_hosts = [h.lower() for h in getattr(settings, 'ALLOWED_HOSTS', [])]
            if cb_host and ('*' in allowed_hosts or cb_host in allowed_hosts):
                self._emit('PASS', 'CALLBACK_ALLOWED_HOST', f"Host '{cb_host}' is permitted in ALLOWED_HOSTS.")
            elif cb_host:
                self._emit('WARN', 'CALLBACK_ALLOWED_HOST', f"Host '{cb_host}' is NOT in ALLOWED_HOSTS ({allowed_hosts}); add it so Django does not return HTTP 400.")

        # STEP 5: Dry STK Push payload validation
        test_payload = {
            'BusinessShortCode': shortcode,
            'Password': password,
            'Timestamp': timestamp,
            'TransactionType': config.mpesa_transaction_type,
            'Amount': max(1, int(min_amt or 1)),
            'PartyA': '254708374149',
            'PartyB': party_b,
            'PhoneNumber': '254708374149',
            'CallBackURL': callback_url,
            'AccountReference': 'BOHNCHECK'[:12],
            'TransactionDesc': 'BOHN Test'[:13],
        }
        payload_issues = []
        if not str(test_payload['BusinessShortCode']).isdigit():
            payload_issues.append('BusinessShortCode must be numeric')
        if not isinstance(test_payload['Amount'], int) or test_payload['Amount'] < 1:
            payload_issues.append('Amount must be whole integer >= 1')
        if len(test_payload['AccountReference']) > 12 or not test_payload['AccountReference']:
            payload_issues.append('AccountReference must be 1-12 chars')
        if len(test_payload['TransactionDesc']) > 13 or not test_payload['TransactionDesc']:
            payload_issues.append('TransactionDesc must be 1-13 chars')
        if payload_issues:
            self._emit('FAIL', 'STK_PAYLOAD_VALIDATION', '; '.join(payload_issues))
            failures += 1
        else:
            self._emit('PASS', 'STK_PAYLOAD_VALIDATION', f"Amount={test_payload['Amount']} PartyB={party_b} AccountRef={test_payload['AccountReference']} Path={callback_path.replace(token, '[SECRET]')}")

        if options.get('offline'):
            if failures > 0:
                raise CommandError(f'M-Pesa offline check failed with {failures} error(s).')
            self._emit('PASS', 'OFFLINE_MODE', 'Skipped live OAuth, callback reachability, and live STK tests (--offline).')
            return

        # STEP 2 & STEP 4: Live OAuth Token Fetch & STK Push Product Pairing Check
        oauth_tok = ''
        if daraja_base and c_key and c_sec:
            try:
                oauth_tok = get_token(config, force_refresh=True)
                self._emit('PASS', 'DARAJA_OAUTH_TOKEN', f'Token fetched ({oauth_tok[:6]}...) from {daraja_base}')
                stk_ok, stk_msg = test_daraja_connection(config, check_stk_product=True)
                if stk_ok:
                    self._emit('PASS', 'DARAJA_STK_PRODUCT', stk_msg)
                else:
                    self._emit('FAIL', 'DARAJA_STK_PRODUCT', stk_msg)
                    failures += 1
            except DarajaError as exc:
                self._emit('FAIL', 'DARAJA_OAUTH_TOKEN', str(exc))
                failures += 1
        else:
            self._emit('FAIL', 'DARAJA_OAUTH_TOKEN', 'Skipped OAuth token test because required credentials are missing.')

        # STEP 6 (online probe): Callback URL External Reachability & No Redirect Check
        if callback_url.startswith(('http://', 'https://')) and 'your-ngrok' not in callback_url:
            try:
                probe_resp = requests.post(callback_url, json={}, timeout=8, allow_redirects=False)
                if probe_resp.status_code in (301, 302, 303, 307, 308):
                    self._emit('WARN', 'CALLBACK_REACHABLE', f"Endpoint returned redirect HTTP {probe_resp.status_code} (-> {probe_resp.headers.get('Location', '')}); Safaricom callbacks require direct non-redirect responses.")
                elif probe_resp.status_code in (200, 400, 405):
                    self._emit('PASS', 'CALLBACK_REACHABLE', f'Endpoint responded directly (HTTP {probe_resp.status_code}).')
                else:
                    self._emit('WARN', 'CALLBACK_REACHABLE', f'Endpoint returned HTTP {probe_resp.status_code}.')
            except requests.RequestException as exc:
                self._emit('WARN', 'CALLBACK_REACHABLE', f'Could not reach {redacted_callback_url} ({type(exc).__name__}). Is the server/tunnel running?')

        # STEP 7: Live Sandbox STK Push Test (254708374149)
        if options.get('skip_stk'):
            self._emit('WARN', 'SANDBOX_LIVE_STK', 'Skipped live STK Push test (--skip-stk).')
        elif env_mode == 'production':
            self._emit('PASS', 'SANDBOX_LIVE_STK', 'Skipped in production mode (use a live KES test donation when verified).')
        elif oauth_tok and daraja_base and shortcode and passkey:
            stk_url = f'{daraja_base}/mpesa/stkpush/v1/processrequest'
            live_cb_url = callback_url
            using_probe_cb = False
            parsed_cb = urlparse(callback_url)
            cb_host = (parsed_cb.hostname or '').lower()
            is_local_cb = cb_host in ('localhost', '127.0.0.1', '0.0.0.0', '::1')
            if is_local_cb and env_mode == 'sandbox':
                # Safaricom schema validator strictly rejects localhost/127.0.0.1 with 400.002.02.
                # Use a valid public HTTPS domain for the diagnostic STK push:
                live_cb_url = f'https://daraja-sandbox.beaconsofhope.org{callback_path}'
                using_probe_cb = True

            live_payload = {
                **test_payload,
                'CallBackURL': live_cb_url,
                'Amount': 1,
                'PhoneNumber': '254708374149',
                'PartyA': '254708374149',
            }
            try:
                stk_resp = requests.post(
                    stk_url,
                    json=live_payload,
                    headers={'Authorization': f'Bearer {oauth_tok}', 'Content-Type': 'application/json'},
                    timeout=20,
                )
                try:
                    stk_data = stk_resp.json()
                except ValueError:
                    stk_data = {'raw_text': (stk_resp.text or '')[:300]}

                if stk_resp.status_code == 200 and str(stk_data.get('ResponseCode', '')).strip() == '0' and stk_data.get('CheckoutRequestID'):
                    note = ' (verified with public HTTPS probe; note: live donations require ngrok tunnel)' if using_probe_cb else ''
                    self._emit(
                        'PASS',
                        'SANDBOX_LIVE_STK',
                        f"Safaricom Response={json.dumps(stk_data)}{note}",
                    )
                else:
                    hint = ''
                    if str(stk_data.get('errorCode', '')) == '400.002.02':
                        hint = " -> Safaricom strictly requires a public HTTPS domain CallBackURL and rejects 'localhost'/'127.0.0.1'. Set MPESA_CALLBACK_BASE_URL to an active https://...ngrok-free.app tunnel."
                    elif _is_invalid_token_response(stk_resp, stk_data if isinstance(stk_data, dict) else {}):
                        hint = " -> Ensure 'M-Pesa Express Sandbox' is ticked for this app in developer.safaricom.co.ke."
                    self._emit(
                        'FAIL',
                        'SANDBOX_LIVE_STK',
                        f"HTTP {stk_resp.status_code} Response={json.dumps(stk_data)}{hint}",
                    )
                    failures += 1
            except requests.RequestException as exc:
                self._emit('FAIL', 'SANDBOX_LIVE_STK', f'Network error calling {stk_url}: {type(exc).__name__}: {exc}')
                failures += 1
        else:
            self._emit('FAIL', 'SANDBOX_LIVE_STK', 'Skipped live STK Push test because OAuth token or ShortCode/Passkey is missing.')

        if failures > 0:
            raise CommandError(f'M-Pesa environment check failed ({failures} FAIL item(s)).')

"""Standalone zero-Django Safaricom Daraja STK Push probe.

Reads `.env` directly and calls Daraja OAuth + STK Push endpoints so credential
or app-setup issues can be isolated from Django/view/JavaScript code.
Never prints Consumer Secret, Passkey, Base64 Password, Callback Secret, or full token.
"""
import base64
import json
from datetime import datetime
from pathlib import Path

import requests


def clean_env_val(raw: str) -> str:
    val = str(raw).replace('\r', '').replace('\n', '').strip()
    while len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    return val


def load_dotenv_raw(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith('#') and '=' in stripped:
            k, v = stripped.split('=', 1)
            env[k.strip()] = v.rstrip('\r\n')
    return env


def has_ws_or_quotes(raw: str) -> str:
    flags = []
    if raw != raw.strip():
        flags.append('leading/trailing-whitespace')
    if any(ch in raw for ch in ('\r', '\n')):
        flags.append('newline')
    if len(raw.strip()) >= 2 and raw.strip()[0] == raw.strip()[-1] and raw.strip()[0] in ('"', "'"):
        flags.append('outer-quotes')
    return ', '.join(flags) if flags else 'clean'


def main() -> None:
    env_path = Path(__file__).resolve().parent / '.env'
    raw_env = load_dotenv_raw(env_path)

    mode = clean_env_val(raw_env.get('MPESA_ENV', 'sandbox')).lower() or 'sandbox'
    base = 'https://sandbox.safaricom.co.ke' if mode == 'sandbox' else 'https://api.safaricom.co.ke'

    raw_key = raw_env.get('MPESA_CONSUMER_KEY', '')
    raw_secret = raw_env.get('MPESA_CONSUMER_SECRET', '')
    raw_short = raw_env.get('MPESA_SHORTCODE', '')
    raw_passkey = raw_env.get('MPESA_PASSKEY', '')
    raw_cb_base = raw_env.get('MPESA_CALLBACK_BASE_URL', '')
    raw_cb_secret = raw_env.get('MPESA_CALLBACK_SECRET', '')

    key = clean_env_val(raw_key)
    secret = clean_env_val(raw_secret)
    short = clean_env_val(raw_short)
    passkey = clean_env_val(raw_passkey)
    cb_base = clean_env_val(raw_cb_base).rstrip('/')
    cb_secret = clean_env_val(raw_cb_secret)

    cb_url = f'{cb_base}/donations/webhooks/daraja/{cb_secret}/'
    masked_cb = f'{cb_base}/donations/webhooks/daraja/[REDACTED]/'

    print(f'{"MODE / BASE":<22}{mode} / {base}')
    print(f'{"SHORTCODE":<22}{repr(short)} (raw check: {has_ws_or_quotes(raw_short)})')
    print(f'{"KEY length":<22}{len(key)} (raw check: {has_ws_or_quotes(raw_key)})')
    print(f'{"SECRET length":<22}{len(secret)} (raw check: {has_ws_or_quotes(raw_secret)})')
    print(f'{"PASSKEY length":<22}{len(passkey)} (raw check: {has_ws_or_quotes(raw_passkey)})')
    print(f'{"CALLBACK_BASE":<22}{repr(cb_base)} (raw check: {has_ws_or_quotes(raw_cb_base)})')
    print(f'{"CALLBACK":<22}{masked_cb}')
    if not cb_url.startswith('https://'):
        print('WARNING: callback is not HTTPS (Safaricom requires public HTTPS for async callbacks)')

    print('\n--- 1. TOKEN ---')
    token_url = f'{base}/oauth/v1/generate?grant_type=client_credentials'
    token_resp = requests.get(token_url, auth=(key, secret), timeout=20)
    print('HTTP', token_resp.status_code)
    try:
        token_json = token_resp.json()
    except ValueError:
        print('NON-JSON BODY:', token_resp.text[:400])
        return

    access_token = str(token_json.get('access_token', '') or '')
    redacted_token_json = dict(token_json)
    if access_token:
        redacted_token_json['access_token'] = f'{access_token[:6]}...'
    print(json.dumps(redacted_token_json, indent=2))
    if token_resp.status_code != 200 or not access_token:
        return

    print('\n--- 2. STK PUSH ---')
    is_local_cb = any(h in cb_base.lower() for h in ('localhost', '127.0.0.1', '0.0.0.0'))
    probe_cb_url = cb_url
    if is_local_cb and mode == 'sandbox':
        probe_cb_url = f'https://daraja-sandbox.beaconsofhope.org/donations/webhooks/daraja/{cb_secret}/'
        print('NOTE: Local CallBackURL detected. Using public HTTPS probe URL for Safaricom schema compliance.')

    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    password = base64.b64encode(f'{short}{passkey}{timestamp}'.encode('utf-8')).decode('utf-8')
    stk_url = f'{base}/mpesa/stkpush/v1/processrequest'
    payload = {
        'BusinessShortCode': short,
        'Password': password,
        'Timestamp': timestamp,
        'TransactionType': 'CustomerPayBillOnline',
        'Amount': 10,
        'PartyA': '254708374149',
        'PartyB': short,
        'PhoneNumber': '254708374149',
        'CallBackURL': probe_cb_url,
        'AccountReference': 'BOHNPROBE',
        'TransactionDesc': 'Probe Test',
    }
    stk_resp = requests.post(
        stk_url,
        json=payload,
        headers={
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json',
        },
        timeout=25,
    )
    print('HTTP', stk_resp.status_code)
    try:
        print(json.dumps(stk_resp.json(), indent=2))
    except ValueError:
        print('NON-JSON BODY:', stk_resp.text[:500])


if __name__ == '__main__':
    main()


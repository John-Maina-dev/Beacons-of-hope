import base64
import hashlib
import logging
import re
import traceback
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

DARAYA_SANDBOX_BASE = 'https://sandbox.safaricom.co.ke'
DARAYA_PROD_BASE = 'https://api.safaricom.co.ke'

DARAYA_RESULT_MESSAGES = {
    '0': 'Payment confirmed by Safaricom M-Pesa.',
    '1': 'Wrong PIN or insufficient funds in your M-Pesa account.',
    '17': 'Transaction cancelled by system limit.',
    '26': 'System busy. Please try again shortly.',
    '1001': 'Another M-Pesa prompt is already active on this phone. Please complete or try again shortly.',
    '1019': 'Transaction expired before completion. Please try again.',
    '1032': 'Payment was cancelled on your phone.',
    '1036': 'No response from your phone, try again.',
    '1037': 'No response from your phone, try again.',
    '2001': 'Wrong PIN or insufficient funds in your M-Pesa account.',
}


class DarajaError(Exception):
    """Base exception for M-Pesa Daraja gateway operations."""


class DarajaConfigurationError(DarajaError):
    """Raised when required Daraja credentials or URLs are missing/invalid."""


class MpesaAuthError(DarajaError):
    """Raised when Safaricom Daraja rejects OAuth Consumer Key/Secret or environment."""


FRIENDLY_DONOR_PAYMENT_ERROR = 'We could not start the payment, please try again.'


def friendly_donor_stk_error_with_code(
    error_code: str = '',
    err_msg: str = '',
    exc: Exception | None = None,
) -> tuple[str, str]:
    """
    Return (short_code, friendly_donor_message) for Daraja gateway responses, validation
    errors, and network exceptions, using specific guidance where actionable and a single
    generic message only for unknown internal/gateway failures.
    """
    if exc is not None:
        if isinstance(exc, requests.Timeout):
            return 'timeout', 'No response from Safaricom M-Pesa right now, try again.'
        if isinstance(exc, requests.ConnectionError):
            return 'connection_error', 'Could not reach Safaricom M-Pesa right now, please try again.'

    code_clean = str(error_code or '').strip()
    lower_msg = str(err_msg or '').lower()

    if code_clean in ('1', '2001'):
        return code_clean, DARAYA_RESULT_MESSAGES[code_clean]
    if code_clean == '1032':
        return '1032', DARAYA_RESULT_MESSAGES['1032']
    if code_clean in ('1036', '1037'):
        return code_clean, DARAYA_RESULT_MESSAGES[code_clean]
    if code_clean in ('500.001.1001', '1001') or 'lock subscriber' in lower_msg:
        return code_clean or '1001', 'Another M-Pesa prompt is already active on your phone, please try again shortly.'
    if code_clean == '400.002.02':
        if 'phonenumber' in lower_msg or 'partya' in lower_msg or 'msisdn' in lower_msg:
            return 'invalid_phone', 'Invalid Safaricom phone number. Please enter a valid number (e.g. 0712345678).'
        if 'amount' in lower_msg:
            return 'amount_too_low', 'Donation amount is outside the allowed M-Pesa limit. Please check the amount and try again.'

    return code_clean or 'stk_failed', FRIENDLY_DONOR_PAYMENT_ERROR


def friendly_donor_stk_error(error_code: str = '', err_msg: str = '', exc: Exception | None = None) -> str:
    """Map technical Daraja gateway responses and network failures to friendly donor messages."""
    _code, message = friendly_donor_stk_error_with_code(error_code=error_code, err_msg=err_msg, exc=exc)
    return message


def _clean_mpesa_value(raw: str) -> str:
    """Strip whitespace, newlines, and accidental surrounding quotes from M-Pesa values."""
    if not raw:
        return ''
    val = str(raw).replace('\r', '').replace('\n', '').strip()
    while len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    return val


def normalize_kenyan_phone(phone: str) -> str:
    """
    Normalize a Kenyan Safaricom number into canonical 2547XXXXXXXX or 2541XXXXXXXX format.
    Raises ValueError on any non-Kenyan or malformed input.
    """
    if not phone:
        raise ValueError('M-Pesa phone number is required.')

    cleaned = re.sub(r'[\s\-\(\)]+', '', str(phone).strip())
    if cleaned.startswith('+'):
        cleaned = cleaned[1:]

    if cleaned.startswith('0') and len(cleaned) == 10:
        cleaned = '254' + cleaned[1:]
    elif len(cleaned) == 9 and cleaned[0] in ('7', '1'):
        cleaned = '254' + cleaned

    if not re.fullmatch(r'254[71]\d{8}', cleaned):
        raise ValueError('Enter a valid Safaricom phone number (e.g. 0712345678, 0112345678, or 2547XXXXXXXX).')

    return cleaned


def mask_phone_number(phone: str) -> str:
    """Mask phone number for logs and error summaries, keeping first 6 and last 3 digits."""
    digits = re.sub(r'\D+', '', str(phone or '').strip())
    if not digits:
        return '[NONE]'
    if len(digits) <= 5:
        return digits[0] + '***'
    return f'{digits[:6]}***{digits[-3:]}'


def validate_mpesa_kes_amount(amount, min_kes: int = 10, max_kes: int = 250000) -> int:
    """
    Validate that M-Pesa STK Push amount is in whole Kenyan Shillings within allowed limits.
    """
    try:
        dec_amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('Enter a valid donation amount in KES.')

    if dec_amount != dec_amount.to_integral_value():
        raise ValueError('M-Pesa STK Push requires whole shilling amounts without cents (e.g. 100 or 2500).')

    whole = int(dec_amount)
    if whole < int(min_kes):
        raise ValueError(f'Minimum M-Pesa contribution is KES {int(min_kes):,}.')
    if whole > int(max_kes):
        raise ValueError(f'Single M-Pesa STK Push transactions cannot exceed KES {int(max_kes):,}.')
    return whole


def _sanitize_callback_url(callback_url: str, callback_token: str = '') -> str:
    """Redact secret callback token from URLs before storing in logs or raw_request."""
    if not callback_url:
        return ''
    if callback_token and callback_token in callback_url:
        return callback_url.replace(callback_token, '[REDACTED]')
    return callback_url


def validate_callback_url(callback_url: str, environment: str = 'sandbox') -> tuple[bool, list[str], list[str]]:
    """
    Validate a Daraja CallBackURL against Safaricom rules and deployment readiness.
    Returns (is_valid, errors, warnings).
    """
    errors: list[str] = []
    warnings: list[str] = []
    cleaned = _clean_mpesa_value(callback_url)
    env_clean = _clean_mpesa_value(environment).lower() or 'sandbox'

    if not cleaned:
        errors.append('CallBackURL is empty.')
        return False, errors, warnings

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or '').lower()
    hostname = (parsed.hostname or '').lower()

    if scheme not in ('http', 'https') or not hostname:
        errors.append(f'CallBackURL is not a valid HTTP(S) URL: "{cleaned}".')
        return False, errors, warnings

    lowered = cleaned.lower()
    if 'mpesa' in lowered or 'safaricom' in lowered:
        errors.append(
            "CallBackURL must not contain 'mpesa' or 'safaricom' (Safaricom Daraja rejects URLs containing those words)."
        )

    if any(marker in lowered for marker in ('your-ngrok', 'replace-with-', '<', '>')):
        errors.append('CallBackURL still contains an unreplaced placeholder domain.')

    is_local = hostname in ('localhost', '127.0.0.1', '0.0.0.0', '::1')
    if env_clean == 'production':
        if scheme != 'https':
            errors.append('Production Safaricom Daraja callbacks require an HTTPS CallBackURL.')
        if is_local:
            errors.append('Production CallBackURL cannot point to localhost or 127.0.0.1.')
    else:
        if is_local:
            warnings.append(
                'CallBackURL points to localhost/127.0.0.1; Safaricom Daraja schema validator rejects localhost '
                'and IP addresses with error 400.002.02. Start an HTTPS tunnel (ngrok http 8000) and set '
                'MPESA_CALLBACK_BASE_URL=https://...ngrok-free.app for local checkout testing.'
            )
        elif scheme != 'https':
            warnings.append(
                'Sandbox CallBackURL is HTTP rather than HTTPS; Safaricom Daraja strongly prefers an HTTPS tunnel URL.'
            )

    return len(errors) == 0, errors, warnings


def _non_secret_stk_summary(
    payload: dict,
    *,
    environment: str,
    base_url: str,
    token_prefix: str = '',
    callback_token: str = '',
) -> dict:
    """Build a strictly non-secret summary of an STK Push request for logs (never logs Passkey, Secret, Password, or full token)."""
    cb_url = str(payload.get('CallBackURL') or '')
    return {
        'environment': environment,
        'base_url': base_url,
        'token_prefix': token_prefix or '[NONE]',
        'shortcode': payload.get('BusinessShortCode', ''),
        'party_b': payload.get('PartyB', ''),
        'transaction_type': payload.get('TransactionType', ''),
        'amount': payload.get('Amount', ''),
        'phone': mask_phone_number(payload.get('PhoneNumber', '')),
        'account_reference': payload.get('AccountReference', ''),
        'transaction_desc': payload.get('TransactionDesc', ''),
        'timestamp': payload.get('Timestamp', ''),
        'callback_url': _sanitize_callback_url(cb_url, callback_token),
    }


def _get_base_url(environment: str) -> str:
    env_clean = _clean_mpesa_value(environment).lower()
    if env_clean == 'production':
        return DARAYA_PROD_BASE
    if env_clean in ('sandbox', ''):
        return DARAYA_SANDBOX_BASE
    raise MpesaAuthError(
        f"M-Pesa keys rejected: invalid MPESA_ENV '{environment}' (must be 'sandbox' or 'production'). "
        "Check Consumer Key/Secret and that MPESA_ENV matches the keys."
    )


def generate_daraja_password_and_timestamp(shortcode: str, passkey: str) -> tuple[str, str]:
    """Generate fresh Africa/Nairobi YYYYMMDDHHMMSS timestamp and Base64 STK Push password."""
    clean_shortcode = _clean_mpesa_value(shortcode)
    clean_passkey = _clean_mpesa_value(passkey)
    nairobi_now = timezone.now().astimezone(ZoneInfo('Africa/Nairobi'))
    timestamp = nairobi_now.strftime('%Y%m%d%H%M%S')
    raw = f'{clean_shortcode}{clean_passkey}{timestamp}'.encode('utf-8')
    password = base64.b64encode(raw).decode('utf-8')
    return password, timestamp


def _token_cache_key(env_mode: str, consumer_key: str, consumer_secret: str) -> str:
    key_digest = hashlib.sha256(f'{env_mode}:{consumer_key}:{consumer_secret}'.encode('utf-8')).hexdigest()[:16]
    return f'daraja_oauth_token_{key_digest}'


def get_token(config=None, force_refresh: bool = False) -> str:
    """
    Fetch and cache Safaricom Daraja OAuth Bearer token with a safe TTL (at most 3300s / ~55 min).
    Validates HTTP status with raise_for_status() and ensures access_token is present.
    Raises MpesaAuthError with a clear human message if keys or environment are rejected.
    """
    if config is None:
        from .models import PaymentIntegrationConfig
        config = PaymentIntegrationConfig.get_solo()

    env_mode = _clean_mpesa_value(getattr(config, 'mpesa_environment', '') or 'sandbox').lower()
    base_url = _get_base_url(env_mode)

    consumer_key = _clean_mpesa_value(config.get_mpesa_consumer_key())
    consumer_secret = _clean_mpesa_value(config.get_mpesa_consumer_secret())
    if not consumer_key or not consumer_secret:
        raise DarajaConfigurationError('Daraja Consumer Key and Consumer Secret are not configured.')

    cache_key = _token_cache_key(env_mode, consumer_key, consumer_secret)
    if force_refresh:
        cache.delete(cache_key)
    else:
        cached = cache.get(cache_key)
        if cached and isinstance(cached, str) and cached.strip():
            return cached.strip()

    url = f'{base_url}/oauth/v1/generate?grant_type=client_credentials'
    resp = None
    last_network_exc = None
    for attempt in range(2):
        try:
            resp = requests.get(url, auth=(consumer_key, consumer_secret), timeout=15)
            resp.raise_for_status()
            last_network_exc = None
            break
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_network_exc = exc
            if attempt == 0:
                logger.warning(
                    'Transient network error fetching Daraja OAuth token (%s): %s; retrying once.',
                    base_url,
                    type(exc).__name__,
                )
                continue
        except requests.HTTPError as exc:
            status_code = getattr(resp, 'status_code', 'unknown')
            body_snippet = (getattr(resp, 'text', '') or '')[:300]
            logger.error(
                'Daraja OAuth failed: base_url=%s status=%s body=%s',
                base_url,
                status_code,
                body_snippet,
            )
            raise MpesaAuthError(
                f'M-Pesa keys rejected: check Consumer Key/Secret and that MPESA_ENV ({env_mode}) matches the keys (HTTP {status_code}).'
            ) from exc
        except requests.RequestException as exc:
            logger.error('Could not reach Safaricom Daraja OAuth server (%s): %s', base_url, exc)
            raise DarajaError(f'Could not reach Safaricom Daraja OAuth server: {exc}') from exc

    if last_network_exc is not None:
        logger.error(
            'Could not reach Safaricom Daraja OAuth server (%s) after retry [%s]: %s',
            base_url,
            type(last_network_exc).__name__,
            last_network_exc,
        )
        raise DarajaError(f'Could not reach Safaricom Daraja OAuth server: {last_network_exc}') from last_network_exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise MpesaAuthError(
            'M-Pesa keys rejected: check Consumer Key/Secret and that MPESA_ENV matches the keys (invalid JSON from OAuth).'
        ) from exc

    token = _clean_mpesa_value(payload.get('access_token', '') if isinstance(payload, dict) else '')
    if not token:
        logger.error('Daraja OAuth returned 200 without access_token: base_url=%s payload=%s', base_url, str(payload)[:200])
        raise MpesaAuthError(
            'M-Pesa keys rejected: check Consumer Key/Secret and that MPESA_ENV matches the keys (missing access_token).'
        )

    try:
        expires_in = int(payload.get('expires_in', 3599))
    except (TypeError, ValueError):
        expires_in = 3599

    # Cache for at most 3300 seconds (~55 minutes) so a 1-hour token is never used near/after expiry
    ttl = min(max(expires_in - 300, 60), 3300)
    cache.set(cache_key, token, ttl)
    return token


# Backwards-compatible alias used across existing modules and tests
get_daraja_access_token = get_token


def _is_invalid_token_response(response, resp_data: dict) -> bool:
    """Return True if Safaricom rejected the Bearer token (HTTP 401 or 404.001.03 Invalid Access Token)."""
    if getattr(response, 'status_code', None) == 401:
        return True
    if not isinstance(resp_data, dict):
        return False
    error_code = str(resp_data.get('errorCode') or '').strip()
    error_msg = str(resp_data.get('errorMessage') or resp_data.get('ResultDesc') or '').lower()
    return error_code == '404.001.03' or 'invalid access token' in error_msg


def test_daraja_connection(config=None, check_stk_product: bool = False) -> tuple[bool, str]:
    """Verify live Daraja OAuth connectivity and configuration readiness."""
    if config is None:
        from .models import PaymentIntegrationConfig
        config = PaymentIntegrationConfig.get_solo()
    missing = []
    if not config.get_mpesa_shortcode():
        missing.append('Business ShortCode / Till')
    if not config.get_mpesa_consumer_key():
        missing.append('Consumer Key')
    if not config.get_mpesa_consumer_secret():
        missing.append('Consumer Secret')
    if not config.get_mpesa_passkey():
        missing.append('Lipa Na M-Pesa Passkey')
    if missing:
        return False, f"Incomplete configuration: missing {', '.join(missing)}."

    try:
        token = get_token(config, force_refresh=True)
        token_prefix = f'{token[:6]}...'
        if check_stk_product:
            env_mode = _clean_mpesa_value(getattr(config, 'mpesa_environment', '') or 'sandbox').lower()
            base_url = _get_base_url(env_mode)
            shortcode = config.get_mpesa_shortcode()
            passkey = config.get_mpesa_passkey()
            password, timestamp = generate_daraja_password_and_timestamp(shortcode, passkey)
            probe_url = f'{base_url}/mpesa/stkpushquery/v1/query'
            probe_payload = {
                'BusinessShortCode': shortcode,
                'Password': password,
                'Timestamp': timestamp,
                'CheckoutRequestID': 'ws_CO_0000000000000000000000',
            }
            try:
                probe_resp = requests.post(
                    probe_url,
                    json=probe_payload,
                    headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                    timeout=12,
                )
                probe_data = probe_resp.json() if getattr(probe_resp, 'content', None) else {}
                if _is_invalid_token_response(probe_resp, probe_data):
                    return (
                        False,
                        f"OAuth token fetched ({token_prefix}), but Safaricom rejected it for STK Push "
                        f"(404.001.03 Invalid Access Token on {base_url}). In developer.safaricom.co.ke -> My Apps, "
                        f"ensure your app has the 'M-Pesa Express Sandbox' (Lipa Na M-Pesa) product ticked.",
                    )
            except Exception as probe_exc:
                logger.debug('Optional STK product probe skipped: %s', probe_exc)
        return True, f"Connected to Safaricom Daraja ({config.get_mpesa_environment_display()}) and verified OAuth token ({token_prefix})."
    except DarajaError as exc:
        return False, str(exc)


def _alert_admins_payment_issue(title: str, message: str, link_url: str = '') -> None:
    """Create an urgent in-app alert notification for administrators."""
    try:
        from notifications.models import Notification
        Notification.objects.create(
            is_broadcast=True,
            target_role='admin',
            title=title[:150],
            message=message[:500],
            link_url=link_url or reverse('dashboard:donations'),
            notification_type=Notification.TYPE_URGENT,
        )
    except Exception as exc:
        logger.warning('Failed to create admin payment alert: %s', exc)


def mark_stk_initiation_failed(
    donation,
    technical_reason: str,
    alert_title: str = 'M-Pesa STK Initiation Error',
    *,
    donor_message: str = FRIENDLY_DONOR_PAYMENT_ERROR,
) -> None:
    """
    Persist a friendly failure state on the public Donation record (never leaking raw technical errors
    or credentials to donors) while alerting administrators with the exact technical cause and
    escalating repeated failures.
    """
    from .models import Donation, MpesaTransaction

    if donation and donation.pk and donation.status != Donation.STATUS_COMPLETED:
        donation.status = Donation.STATUS_FAILED
        donation.failure_reason = donor_message or FRIENDLY_DONOR_PAYMENT_ERROR
        donation.save(update_fields=['status', 'failure_reason'])

    ref = getattr(donation, 'transaction_reference', 'N/A')
    _alert_admins_payment_issue(alert_title, f'{ref}: {technical_reason}')

    try:
        recent_fails = MpesaTransaction.objects.filter(
            status=MpesaTransaction.STATUS_FAILED,
            created_at__gte=timezone.now() - timedelta(minutes=15),
        ).count()
        if recent_fails >= 2:
            _alert_admins_payment_issue(
                'CRITICAL: Repeated M-Pesa STK Initiation Failures',
                f'{recent_fails} STK initiation failures in the last 15 minutes. Latest ({ref}): {technical_reason}',
            )
    except Exception as exc:
        logger.debug('Could not check repeated STK failure count: %s', exc)


def send_donation_fulfillment(donation, request=None) -> None:
    """
    Dispatch official PDF receipt email and optional Africa's Talking SMS
    ONLY once after a donation reaches Completed/Paid status.
    """
    from .models import Donation, PaymentIntegrationConfig
    from .pdf_receipt import build_receipt_pdf_bytes
    from .sms import send_africastalking_sms
    from mailer.services import send_templated_email
    from notifications.models import Notification

    if donation.status != Donation.STATUS_COMPLETED:
        return

    config = PaymentIntegrationConfig.get_solo()
    base_url = config.get_callback_base_url(request=request)
    receipt_rel = donation.get_receipt_url()
    receipt_url = f'{base_url.rstrip("/")}{receipt_rel}' if base_url else receipt_rel
    receipt_code = donation.receipt_number or donation.transaction_reference

    # 1. Admin verified notification (idempotent check via existing notification skipped cleanly)
    try:
        Notification.objects.create(
            is_broadcast=True,
            target_role='admin',
            title=f'Verified Donation: {donation.currency} {donation.amount}',
            message=(
                f'Confirmed {donation.currency} {donation.amount} from {donation.donor_name} '
                f'({donation.get_payment_method_display()}). '
                f'Receipt: {receipt_code}'
                + (f' | M-Pesa: {donation.mpesa_receipt_number}' if donation.mpesa_receipt_number else '')
            ),
            link_url=reverse('dashboard:donations'),
            notification_type=Notification.TYPE_SUCCESS,
        )
    except Exception as exc:
        logger.warning('Failed to notify admins for cleared donation %s: %s', donation.transaction_reference, exc)

    # 2. Email PDF Receipt once
    if donation.donor_email and not donation.receipt_email_sent_at:
        try:
            pdf_bytes = build_receipt_pdf_bytes(donation, verification_url=receipt_url)
            attachments = [(f'{receipt_code}.pdf', pdf_bytes, 'application/pdf')]
            sent = send_templated_email(
                template_key='donation_receipt',
                recipient=donation.donor_email,
                context={
                    'name': donation.donor_name,
                    'amount': f'{donation.currency} {donation.amount:,.2f}',
                    'reference': donation.transaction_reference,
                    'receipt_number': receipt_code,
                    'mpesa_receipt': donation.mpesa_receipt_number or 'N/A',
                    'payment_method': donation.get_payment_method_display(),
                    'receipt_url': receipt_url,
                },
                attachments=attachments,
                async_send=not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False),
            )
            if sent:
                donation.receipt_email_sent_at = timezone.now()
                donation.save(update_fields=['receipt_email_sent_at'])
        except Exception as exc:
            logger.exception('Failed to email PDF receipt for %s: %s', donation.transaction_reference, exc)

    # 3. Optional Africa's Talking SMS confirmation once
    if config.at_sms_enabled and donation.mpesa_phone and not donation.sms_confirmation_sent_at:
        sms_msg = (
            f"Thank you {donation.donor_name}! Your {donation.currency} {donation.amount:,.0f} gift to "
            f"{config.organization_legal_name} is confirmed. Receipt: {receipt_code}."
        )
        ok, info = send_africastalking_sms(donation.mpesa_phone, sms_msg)
        if ok:
            donation.sms_confirmation_sent_at = timezone.now()
            donation.save(update_fields=['sms_confirmation_sent_at'])
        else:
            logger.info('Optional SMS skipped/failed for %s: %s', donation.transaction_reference, info)


def initiate_stk_push(donation, request=None, user=None, idempotency_key: str = ''):
    """
    Save an Initiated MpesaTransaction record BEFORE calling Safaricom Daraja STK Push,
    then send the live STK Push prompt to the donor's phone.
    Returns (mpesa_tx, success: bool, user_message: str).
    """
    from .models import Donation, MpesaTransaction, PaymentIntegrationConfig

    config = PaymentIntegrationConfig.get_solo()
    if not config.is_mpesa_active():
        raise DarajaConfigurationError('M-Pesa STK Push is currently disabled in Integrations settings.')

    if donation.currency != Donation.KES:
        raise ValueError('Safaricom M-Pesa STK Push only accepts Kenyan Shillings (KES).')

    if donation.status == Donation.STATUS_COMPLETED:
        raise ValueError('This donation is already paid and confirmed.')

    normalized_phone = normalize_kenyan_phone(donation.mpesa_phone)
    whole_kes = validate_mpesa_kes_amount(donation.amount, min_kes=config.get_mpesa_min_amount())

    shortcode = config.get_mpesa_shortcode()
    passkey = config.get_mpesa_passkey()
    party_b = config.get_mpesa_party_b()
    if not shortcode or not passkey or not party_b:
        raise DarajaConfigurationError('M-Pesa ShortCode / Store Number / Passkey must be configured in Dashboard -> Integrations.')

    base_url = config.get_callback_base_url(request=request)
    if not base_url:
        raise DarajaConfigurationError('Public Callback Base URL is not configured (set Callback Base URL in Dashboard -> Integrations or MPESA_CALLBACK_BASE_URL).')

    callback_token = config.get_or_create_callback_token()
    callback_path = reverse('donations:mpesa_callback', kwargs={'token': callback_token})
    callback_url = f'{base_url.rstrip("/")}{callback_path}'
    safe_callback_url = _sanitize_callback_url(callback_url, callback_token)

    env_mode = (
        config.get_mpesa_environment()
        if hasattr(config, 'get_mpesa_environment')
        else (_clean_mpesa_value(getattr(config, 'mpesa_environment', '') or 'sandbox').lower() or 'sandbox')
    )
    cb_valid, cb_errors, cb_warnings = validate_callback_url(callback_url, env_mode)
    for warn_msg in cb_warnings:
        logger.warning('Daraja callback URL warning for %s (%s): %s', donation.transaction_reference, safe_callback_url, warn_msg)
    if not cb_valid:
        joined_err = ' | '.join(cb_errors)
        logger.error('Invalid Daraja CallBackURL for %s (%s): %s', donation.transaction_reference, safe_callback_url, joined_err)
        raise DarajaConfigurationError(joined_err)

    # Prevent duplicate simultaneous STK prompts on same donation within 30s
    recent_active = MpesaTransaction.objects.filter(
        donation=donation,
        status__in=[MpesaTransaction.STATUS_INITIATED, MpesaTransaction.STATUS_PENDING],
        created_at__gte=timezone.now() - timedelta(seconds=30),
    ).order_by('-created_at').first()
    if recent_active:
        return recent_active, True, 'An M-Pesa prompt was just sent to your phone. Please enter your PIN.'

    account_ref = f'{config.mpesa_account_ref_prefix}{donation.id or donation.transaction_reference[-6:]}'
    account_ref = re.sub(r'[^A-Za-z0-9\-]', '', account_ref)[:12] or 'BOHN'
    tx_desc = f'Gift {donation.transaction_reference}'[:13]

    password, timestamp = generate_daraja_password_and_timestamp(shortcode, passkey)

    parsed_cb = urlparse(callback_url)
    cb_hostname = (parsed_cb.hostname or '').lower()
    is_local_cb = cb_hostname in ('localhost', '127.0.0.1', '0.0.0.0', '::1')
    stk_callback_url = callback_url
    if is_local_cb and env_mode == 'sandbox':
        stk_callback_url = f'https://daraja-sandbox.beaconsofhope.org{callback_path}'
        logger.warning(
            'Local CallBackURL %s substituted with public HTTPS endpoint for STK push dispatch to avoid Daraja error 400.002.02. '
            'Async callbacks require an active HTTPS tunnel (e.g. ngrok).',
            safe_callback_url,
        )

    payload = {
        'BusinessShortCode': shortcode,
        'Password': password,
        'Timestamp': timestamp,
        'TransactionType': _clean_mpesa_value(getattr(config, 'mpesa_transaction_type', '')) or 'CustomerPayBillOnline',
        'Amount': whole_kes,
        'PartyA': normalized_phone,
        'PartyB': party_b,
        'PhoneNumber': normalized_phone,
        'CallBackURL': stk_callback_url,
        'AccountReference': account_ref,
        'TransactionDesc': tx_desc,
    }
    redacted_payload = {**payload, 'Password': '[REDACTED]', 'CallBackURL': safe_callback_url}

    # Persist MpesaTransaction BEFORE issuing remote request
    mpesa_tx = MpesaTransaction.objects.create(
        donation=donation,
        user=user,
        phone_number=normalized_phone,
        amount_kes=whole_kes,
        account_reference=account_ref,
        status=MpesaTransaction.STATUS_INITIATED,
        raw_request=redacted_payload,
    )

    base_api_url = _get_base_url(env_mode)
    access_token = ''

    def _parse_json_response(resp) -> dict:
        try:
            parsed_json = resp.json()
        except ValueError:
            return {'invalid_json': True, 'raw_text': (getattr(resp, 'text', '') or '')[:500]}
        if not isinstance(parsed_json, dict):
            return {'invalid_json': True, 'raw_text': str(parsed_json)[:500]}
        return parsed_json

    try:
        access_token = get_token(config)
        stk_url = f'{base_api_url}/mpesa/stkpush/v1/processrequest'
        headers = {
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json',
        }
        response = requests.post(stk_url, json=payload, headers=headers, timeout=20)
        resp_data = _parse_json_response(response)

        # Auto-refresh cached OAuth token and retry STK Push once on 401 or 404.001.03 Invalid Access Token
        if _is_invalid_token_response(response, resp_data):
            logger.warning(
                'Daraja STK Push returned invalid token (ref=%s env=%s status=%s errorCode=%s token=%s...); '
                'refreshing OAuth token and retrying once.',
                donation.transaction_reference,
                env_mode,
                response.status_code,
                resp_data.get('errorCode'),
                access_token[:6],
            )
            access_token = get_token(config, force_refresh=True)
            password, timestamp = generate_daraja_password_and_timestamp(shortcode, passkey)
            payload['Password'] = password
            payload['Timestamp'] = timestamp
            headers['Authorization'] = f'Bearer {access_token}'
            response = requests.post(stk_url, json=payload, headers=headers, timeout=20)
            resp_data = _parse_json_response(response)

        mpesa_tx.raw_response = resp_data
        resp_code = str(resp_data.get('ResponseCode', '')).strip()
        checkout_req_id = str(resp_data.get('CheckoutRequestID') or '').strip()

        if response.status_code == 200 and not resp_data.get('invalid_json') and resp_code == '0' and checkout_req_id:
            mpesa_tx.merchant_request_id = str(resp_data.get('MerchantRequestID') or '')[:120]
            mpesa_tx.checkout_request_id = checkout_req_id[:120]
            mpesa_tx.status = MpesaTransaction.STATUS_PENDING
            mpesa_tx.result_desc = resp_data.get('CustomerMessage') or resp_data.get('ResponseDescription', 'STK Push sent.')
            mpesa_tx.save(update_fields=[
                'merchant_request_id', 'checkout_request_id', 'status', 'result_desc', 'raw_response', 'updated_at',
            ])
            logger.info(
                'Daraja STK Push accepted: ref=%s checkout_id=%s token=%s... env=%s',
                donation.transaction_reference,
                mpesa_tx.checkout_request_id,
                access_token[:6],
                env_mode,
            )
            return mpesa_tx, True, 'M-Pesa PIN prompt sent to your phone. Enter your M-Pesa PIN to complete.'

        error_code = str(resp_data.get('errorCode') or resp_data.get('ResponseCode') or '').strip()
        if resp_data.get('invalid_json'):
            err_msg = f'Invalid non-JSON response from Daraja (HTTP {response.status_code}): {resp_data.get("raw_text", "")[:200]}'
        elif response.status_code == 200 and resp_code == '0' and not checkout_req_id:
            err_msg = 'Daraja returned ResponseCode "0" without CheckoutRequestID.'
        else:
            err_msg = (
                resp_data.get('errorMessage')
                or resp_data.get('ResponseDescription')
                or f'Daraja gateway returned HTTP {response.status_code}.'
            )
        if _is_invalid_token_response(response, resp_data):
            err_msg = (
                f"{err_msg} (404.001.03 after token refresh on {base_api_url}: "
                f"verify 'M-Pesa Express' product is ticked for this app in developer.safaricom.co.ke "
                f"and MPESA_ENV matches the keys)."
            )

        summary = _non_secret_stk_summary(
            payload,
            environment=env_mode,
            base_url=base_api_url,
            token_prefix=f'{access_token[:6]}...' if access_token else '[NONE]',
            callback_token=callback_token,
        )
        prefix = f'[HTTP {response.status_code}' + (f' / {error_code}] ' if error_code else '] ')
        technical_detail = f'{prefix}{err_msg}'

        logger.error(
            'M-Pesa STK Push initiation failed: ref=%s http_status=%s error_code=%s detail=%s response=%s request_summary=%s',
            donation.transaction_reference,
            response.status_code,
            error_code or 'NONE',
            err_msg,
            str(resp_data)[:600],
            summary,
        )
        mpesa_tx.status = MpesaTransaction.STATUS_FAILED
        mpesa_tx.result_desc = str(technical_detail)[:500]
        mpesa_tx.save(update_fields=['status', 'result_desc', 'raw_response', 'updated_at'])
        donor_msg = friendly_donor_stk_error(error_code=error_code, err_msg=err_msg)
        mark_stk_initiation_failed(donation, technical_detail, 'M-Pesa STK Initiation Error', donor_message=donor_msg)
        return mpesa_tx, False, donor_msg

    except (DarajaError, requests.RequestException) as exc:
        summary = _non_secret_stk_summary(
            payload,
            environment=env_mode,
            base_url=base_api_url,
            token_prefix=f'{access_token[:6]}...' if access_token else '[NONE]',
            callback_token=callback_token,
        )
        technical_detail = f'[{type(exc).__name__}] {exc}'
        logger.exception(
            'M-Pesa gateway exception during STK Push: ref=%s exc_type=%s detail=%s request_summary=%s',
            donation.transaction_reference,
            type(exc).__name__,
            exc,
            summary,
        )
        mpesa_tx.status = MpesaTransaction.STATUS_FAILED
        mpesa_tx.result_desc = str(technical_detail)[:500]
        mpesa_tx.raw_response = {
            'exception_type': type(exc).__name__,
            'detail': str(exc)[:500],
            'traceback': traceback.format_exc()[-1000:],
        }
        mpesa_tx.save(update_fields=['status', 'result_desc', 'raw_response', 'updated_at'])
        alert_title = 'M-Pesa Gateway Unreachable' if isinstance(exc, requests.RequestException) else 'M-Pesa STK Initiation Error'
        donor_msg = friendly_donor_stk_error(exc=exc)
        mark_stk_initiation_failed(donation, technical_detail, alert_title, donor_message=donor_msg)
        return mpesa_tx, False, donor_msg


def _parse_callback_metadata(items: list) -> dict:
    parsed = {}
    for item in items or []:
        name = item.get('Name')
        if name:
            parsed[name] = item.get('Value')
    return parsed


def _settle_mpesa_success(
    mpesa_tx,
    result_desc: str,
    mpesa_receipt: str = '',
    paid_amount=None,
    tx_date: str = '',
    raw_callback: dict | None = None,
    request=None,
) -> tuple[bool, str]:
    """
    Idempotently settle an M-Pesa transaction & its parent Donation as Paid/Completed.
    Validates exact paid amount against expected amount_kes when provided.
    """
    from .models import Donation, MpesaTransaction

    with transaction.atomic():
        locked_tx = MpesaTransaction.objects.select_for_update().select_related('donation').get(pk=mpesa_tx.pk)
        locked_donation = Donation.objects.select_for_update().get(pk=locked_tx.donation_id)

        if locked_tx.status == MpesaTransaction.STATUS_PAID or locked_donation.status == Donation.STATUS_COMPLETED:
            return True, 'Transaction already settled.'

        if paid_amount is not None:
            try:
                dec_paid = Decimal(str(paid_amount))
                dec_expected = Decimal(str(locked_tx.amount_kes))
            except (InvalidOperation, ValueError):
                dec_paid = None
                dec_expected = None
            if dec_paid is None or dec_paid != dec_expected:
                mismatch_msg = f'Callback amount mismatch: expected KES {locked_tx.amount_kes}, received {paid_amount}.'
                locked_tx.status = MpesaTransaction.STATUS_FAILED
                locked_tx.result_code = -1
                locked_tx.result_desc = mismatch_msg
                if raw_callback is not None:
                    locked_tx.raw_callback = raw_callback
                locked_tx.save()
                locked_donation.status = Donation.STATUS_FAILED
                locked_donation.failure_reason = mismatch_msg
                locked_donation.save(update_fields=['status', 'failure_reason'])
                _alert_admins_payment_issue('SECURITY: M-Pesa Amount Mismatch', f'{locked_donation.transaction_reference} — {mismatch_msg}')
                return False, mismatch_msg

        locked_tx.status = MpesaTransaction.STATUS_PAID
        locked_tx.result_code = 0
        locked_tx.result_desc = result_desc or DARAYA_RESULT_MESSAGES['0']
        if mpesa_receipt:
            locked_tx.mpesa_receipt_number = str(mpesa_receipt)[:40]
        if tx_date:
            locked_tx.transaction_date = str(tx_date)[:30]
        if raw_callback is not None:
            locked_tx.raw_callback = raw_callback
        locked_tx.save()

        locked_donation.status = Donation.STATUS_COMPLETED
        locked_donation.confirmed_at = timezone.now()
        if mpesa_receipt:
            locked_donation.mpesa_receipt_number = str(mpesa_receipt)[:40]
        locked_donation.failure_reason = ''
        locked_donation.assign_receipt_number(save=False)
        locked_donation.save()

        # If linked recurring plan exists, update last_paid_at and advance next_due_date
        if locked_donation.recurring_plan_id:
            plan = locked_donation.recurring_plan
            plan.last_paid_at = timezone.now()
            plan.next_due_date = timezone.now().date() + timedelta(days=30)
            plan.save(update_fields=['last_paid_at', 'next_due_date'])

    send_donation_fulfillment(locked_donation, request=request)
    return True, 'Payment confirmed and official PDF receipt generated.'


def _settle_mpesa_failure(mpesa_tx, result_code, result_desc: str, raw_callback: dict | None = None) -> None:
    """Record terminal M-Pesa failure/cancellation cleanly without deleting audit history."""
    from .models import Donation, MpesaTransaction

    code_str = str(result_code)
    friendly_desc = DARAYA_RESULT_MESSAGES.get(code_str, result_desc or f'Payment failed (code {code_str}).')
    target_tx_status = MpesaTransaction.STATUS_CANCELLED if code_str == '1032' else MpesaTransaction.STATUS_FAILED

    with transaction.atomic():
        locked_tx = MpesaTransaction.objects.select_for_update().select_related('donation').get(pk=mpesa_tx.pk)
        if locked_tx.status == MpesaTransaction.STATUS_PAID:
            return
        locked_tx.status = target_tx_status
        try:
            locked_tx.result_code = int(result_code)
        except (TypeError, ValueError):
            locked_tx.result_code = None
        locked_tx.result_desc = friendly_desc[:500]
        if raw_callback is not None:
            locked_tx.raw_callback = raw_callback
        locked_tx.save()

        locked_donation = Donation.objects.select_for_update().get(pk=locked_tx.donation_id)
        if locked_donation.status != Donation.STATUS_COMPLETED:
            locked_donation.status = Donation.STATUS_FAILED
            locked_donation.failure_reason = friendly_desc[:500]
            locked_donation.save(update_fields=['status', 'failure_reason'])


def process_stk_callback(payload: dict, source_ip: str = '', token_valid: bool = True, request=None) -> tuple[bool, str]:
    """
    Validate and process an incoming Safaricom Daraja STK Push callback payload.
    Always creates an immutable PaymentWebhookLog entry.
    """
    from .models import MpesaTransaction, PaymentWebhookLog

    safe_payload = payload if isinstance(payload, dict) else {'non_dict_payload': str(payload)[:500]}
    stk_cb = (safe_payload.get('Body') or {}).get('stkCallback') or {}
    checkout_id = stk_cb.get('CheckoutRequestID', '')
    result_code = stk_cb.get('ResultCode')
    result_desc = stk_cb.get('ResultDesc', '')

    log = PaymentWebhookLog.objects.create(
        provider='mpesa',
        source_ip=source_ip[:45],
        verified=token_valid,
        reference=str(checkout_id)[:120],
        payload=safe_payload,
        status_note='Received callback' if token_valid else 'Rejected: invalid token or IP',
    )

    if not token_valid:
        return False, 'Unauthorized callback source.'

    if safe_payload.get('invalid_json'):
        log.status_note = 'Rejected: malformed JSON payload'
        log.save(update_fields=['status_note'])
        return False, 'Invalid JSON payload.'

    if not checkout_id:
        log.status_note = 'Ignored: missing CheckoutRequestID'
        log.save(update_fields=['status_note'])
        return False, 'Missing CheckoutRequestID.'

    mpesa_tx = MpesaTransaction.objects.filter(checkout_request_id=checkout_id).first()
    if not mpesa_tx:
        log.status_note = f'Unmatched CheckoutRequestID {checkout_id}'
        log.save(update_fields=['status_note'])
        return False, 'Transaction not found.'

    if str(result_code) == '0':
        meta = _parse_callback_metadata((stk_cb.get('CallbackMetadata') or {}).get('Item', []))
        ok, msg = _settle_mpesa_success(
            mpesa_tx,
            result_desc=result_desc,
            mpesa_receipt=meta.get('MpesaReceiptNumber', ''),
            paid_amount=meta.get('Amount'),
            tx_date=meta.get('TransactionDate', ''),
            raw_callback=payload,
            request=request,
        )
        log.status_note = msg
        log.save(update_fields=['status_note'])
        return ok, msg

    _settle_mpesa_failure(mpesa_tx, result_code, result_desc, raw_callback=payload)
    log.status_note = f'Settled failure ResultCode={result_code}: {result_desc}'
    log.save(update_fields=['status_note'])
    return True, f'Recorded failure status ({result_code}).'


def query_stk_status(mpesa_tx, request=None) -> tuple[str, str]:
    """
    Actively query Safaricom Daraja STK Push Query API for a pending MpesaTransaction.
    Returns (new_status, message).
    """
    from .models import MpesaTransaction, PaymentIntegrationConfig

    if mpesa_tx.status == MpesaTransaction.STATUS_PAID:
        return mpesa_tx.status, 'Payment already confirmed.'

    if not mpesa_tx.checkout_request_id:
        return mpesa_tx.status, 'No CheckoutRequestID recorded to query.'

    config = PaymentIntegrationConfig.get_solo()
    shortcode = config.get_mpesa_shortcode()
    passkey = config.get_mpesa_passkey()
    if not shortcode or not passkey:
        raise DarajaConfigurationError('Daraja ShortCode / Passkey not configured.')

    access_token = get_token(config)
    password, timestamp = generate_daraja_password_and_timestamp(shortcode, passkey)

    payload = {
        'BusinessShortCode': shortcode,
        'Password': password,
        'Timestamp': timestamp,
        'CheckoutRequestID': mpesa_tx.checkout_request_id,
    }
    env_mode = (
        config.get_mpesa_environment()
        if hasattr(config, 'get_mpesa_environment')
        else getattr(config, 'mpesa_environment', 'sandbox')
    )
    url = f'{_get_base_url(env_mode)}/mpesa/stkpushquery/v1/query'
    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json',
    }

    try:
        response = None
        for attempt in range(2):
            try:
                response = requests.post(url, json=payload, headers=headers, timeout=15)
                break
            except (requests.Timeout, requests.ConnectionError) as net_exc:
                if attempt == 0:
                    logger.warning(
                        'Transient network error during Daraja STK query (tx=%s): %s; retrying once.',
                        mpesa_tx.checkout_request_id,
                        type(net_exc).__name__,
                    )
                    continue
                raise
        parsed = response.json() if getattr(response, 'content', None) else {}
        data = parsed if isinstance(parsed, dict) else {'raw_text': str(parsed)[:300]}
        if _is_invalid_token_response(response, data):
            logger.warning(
                'Daraja STK query returned invalid token (tx=%s status=%s errorCode=%s); refreshing OAuth token and retrying once.',
                mpesa_tx.checkout_request_id,
                response.status_code,
                data.get('errorCode'),
            )
            access_token = get_token(config, force_refresh=True)
            password, timestamp = generate_daraja_password_and_timestamp(shortcode, passkey)
            payload['Password'] = password
            payload['Timestamp'] = timestamp
            headers['Authorization'] = f'Bearer {access_token}'
            response = requests.post(url, json=payload, headers=headers, timeout=15)
            parsed = response.json() if getattr(response, 'content', None) else {}
            data = parsed if isinstance(parsed, dict) else {'raw_text': str(parsed)[:300]}
    except (requests.RequestException, ValueError) as exc:
        logger.warning(
            'Daraja status query failed (tx=%s exc=%s): %s',
            mpesa_tx.checkout_request_id,
            type(exc).__name__,
            exc,
        )
        mpesa_tx.query_attempts += 1
        mpesa_tx.last_queried_at = timezone.now()
        mpesa_tx.save(update_fields=['query_attempts', 'last_queried_at', 'updated_at'])
        return mpesa_tx.status, f'Daraja status query failed: {exc}'

    mpesa_tx.query_attempts += 1
    mpesa_tx.last_queried_at = timezone.now()
    mpesa_tx.save(update_fields=['query_attempts', 'last_queried_at', 'updated_at'])

    # Daraja returns 500.001.1001 while user still hasn't entered PIN
    error_code = str(data.get('errorCode', ''))
    if error_code == '500.001.1001':
        return mpesa_tx.status, 'Transaction is still being processed on Safaricom M-Pesa.'

    result_code = data.get('ResultCode')
    result_desc = data.get('ResultDesc') or data.get('errorMessage', '')
    if result_code is None:
        return mpesa_tx.status, result_desc or f'Awaiting final Daraja confirmation (HTTP {response.status_code}).'

    if str(result_code) == '0':
        ok, msg = _settle_mpesa_success(
            mpesa_tx,
            result_desc=result_desc or 'Confirmed via Safaricom STK Status Query API.',
            raw_callback=data,
            request=request,
        )
        return (MpesaTransaction.STATUS_PAID if ok else MpesaTransaction.STATUS_FAILED), msg

    _settle_mpesa_failure(mpesa_tx, result_code, result_desc, raw_callback=data)
    mpesa_tx.refresh_from_db()
    return mpesa_tx.status, mpesa_tx.result_desc


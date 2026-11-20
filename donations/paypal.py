"""
PayPal Orders v2 & Subscriptions v1 server-side integration for Beacons of Hope Network.
Security & integrity invariants:
- Never stores or logs card data, client secrets, or OAuth bearer tokens.
- Never trusts browser-reported status, amount, or currency.
- Marks a Donation as Paid (STATUS_COMPLETED) ONLY when PayPal server-to-server capture
  or cryptographically verified webhook confirms status == COMPLETED AND exact amount & currency match.
- All webhook events are signature-verified via PayPal /v1/notifications/verify-webhook-signature
  and deduplicated idempotently by event_id.
"""
import hashlib
import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation

import requests
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

PAYPAL_SUPPORTED_CURRENCIES = ('USD', 'EUR', 'GBP')
PAYPAL_PRIMARY_CURRENCIES = ('USD', 'EUR')
FRIENDLY_PAYPAL_DONOR_ERROR = (
    'We could not complete your PayPal donation right now. No funds were captured — '
    'please try again or choose another payment method.'
)
_TRUSTED_CERT_PREFIXES = (
    'https://api.paypal.com/',
    'https://api.sandbox.paypal.com/',
    'https://api-m.paypal.com/',
    'https://api-m.sandbox.paypal.com/',
)


class PayPalError(Exception):
    """Raised when PayPal API configuration or communication fails."""


def _quantize_money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal('0.01'))


def _clean_text(value: str) -> str:
    if not value:
        return ''
    val = str(value).replace('\r', '').replace('\n', '').strip()
    while len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    return val


def _log_audit(action: str, *, details: str, target_model: str = 'Donation', target_id: str = '', request=None, actor=None):
    try:
        from core.models import AuditLog
        AuditLog.log(
            action,
            actor=actor,
            target_model=target_model,
            target_id=str(target_id),
            details=details[:500],
            request=request,
        )
    except Exception:
        logger.debug('AuditLog write skipped for %s', action)


def _alert_admins(title: str, message: str):
    try:
        from donations.mpesa import _alert_admins_payment_issue
        _alert_admins_payment_issue(title, message)
    except Exception:
        logger.warning('Admin alert skipped (%s): %s', title, message)


def get_paypal_base_url(config=None) -> str:
    if config is None:
        from .models import PaymentIntegrationConfig
        config = PaymentIntegrationConfig.get_solo()
    return config.get_paypal_base_url()


def _token_cache_key(env_mode: str, client_id: str, client_secret: str) -> str:
    sig = hashlib.sha256(f'{env_mode}:{client_id}:{client_secret}'.encode('utf-8')).hexdigest()[:20]
    return f'bohn:paypal_oauth_token:{env_mode}:{sig}'


def get_paypal_access_token(config=None, force_refresh: bool = False) -> str:
    """
    Fetch and cache a PayPal OAuth2 Bearer token from the sandbox or live API.
    Never logs client_secret or bearer tokens.
    """
    if config is None:
        from .models import PaymentIntegrationConfig
        config = PaymentIntegrationConfig.get_solo()

    client_id = _clean_text(config.get_paypal_client_id())
    client_secret = _clean_text(config.get_paypal_client_secret())
    if not client_id or not client_secret:
        raise PayPalError('PayPal Client ID and Client Secret are not configured.')

    env_mode = config.get_paypal_environment()
    base_url = config.get_paypal_base_url()
    cache_key = _token_cache_key(env_mode, client_id, client_secret)

    if force_refresh:
        cache.delete(cache_key)
    else:
        cached = cache.get(cache_key)
        if cached and isinstance(cached, str) and cached.strip():
            return cached.strip()

    url = f'{base_url}/v1/oauth2/token'
    resp = None
    last_exc = None
    for attempt in range(2):
        try:
            resp = requests.post(
                url,
                auth=(client_id, client_secret),
                data={'grant_type': 'client_credentials'},
                headers={'Accept': 'application/json', 'Accept-Language': 'en_US'},
                timeout=15,
            )
            last_exc = None
            break
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_exc = exc
            if attempt == 0:
                logger.warning('Transient PayPal OAuth network error (%s): %s; retrying once.', base_url, type(exc).__name__)
                continue
        except requests.RequestException as exc:
            raise PayPalError(f'Could not reach PayPal API ({base_url}): {type(exc).__name__}') from exc

    if last_exc is not None:
        raise PayPalError(f'Could not reach PayPal API ({base_url}) after retry: {type(last_exc).__name__}') from last_exc

    if resp.status_code != 200:
        err_code = ''
        err_desc = ''
        try:
            err_json = resp.json()
            err_code = str(err_json.get('error') or '')
            err_desc = str(err_json.get('error_description') or '')
        except ValueError:
            err_desc = (resp.text or '')[:180]
        logger.error(
            'PayPal OAuth failed: env=%s base_url=%s status=%s error=%s',
            env_mode,
            base_url,
            resp.status_code,
            err_code or 'unknown',
        )
        raise PayPalError(
            f'PayPal authentication failed (HTTP {resp.status_code} {err_code}): '
            f'{err_desc or "Verify Client ID, Client Secret, and PAYPAL_ENV (" + env_mode + ")."}'
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise PayPalError('PayPal OAuth returned invalid JSON.') from exc

    token = _clean_text(payload.get('access_token', '') if isinstance(payload, dict) else '')
    if not token:
        raise PayPalError('PayPal OAuth response did not include an access_token.')

    try:
        expires_in = int(payload.get('expires_in', 32000))
    except (TypeError, ValueError):
        expires_in = 3600
    ttl = min(max(expires_in - 300, 60), 3300)
    cache.set(cache_key, token, ttl)
    return token


def test_paypal_connection(config=None) -> tuple[bool, str, dict]:
    """
    Live connectivity & credentials check against PayPal's configured sandbox or live endpoint.
    Never exposes or logs Client Secret or Bearer tokens.
    """
    if config is None:
        from .models import PaymentIntegrationConfig
        config = PaymentIntegrationConfig.get_solo()

    env_mode = config.get_paypal_environment()
    base_url = config.get_paypal_base_url()
    currency = config.get_paypal_currency()
    masked = config.masked_secrets
    diag = {
        'environment': env_mode,
        'base_url': base_url,
        'currency': currency,
        'client_id_masked': masked.get('paypal_client_id', ''),
        'client_secret_masked': masked.get('paypal_client_secret', ''),
        'webhook_id_set': bool(config.get_paypal_webhook_id()),
        'webhook_verified_in_paypal': None,
    }

    missing = []
    if not config.get_paypal_client_id():
        missing.append('PAYPAL_CLIENT_ID')
    if not config.get_paypal_client_secret():
        missing.append('PAYPAL_CLIENT_SECRET')
    if missing:
        return (
            False,
            f'PayPal credentials incomplete ({", ".join(missing)} missing). Add them to .env or the superuser PayPal panel.',
            diag,
        )

    try:
        token = get_paypal_access_token(config, force_refresh=True)
    except PayPalError as exc:
        return False, str(exc), diag

    # Optionally check configured Webhook ID against PayPal if present
    webhook_id = config.get_paypal_webhook_id()
    webhook_note = 'Webhook ID not set yet (set PAYPAL_WEBHOOK_ID to verify incoming webhooks).'
    if webhook_id:
        try:
            wh_resp = requests.get(
                f'{base_url}/v1/notifications/webhooks/{webhook_id}',
                headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json'},
                timeout=12,
            )
            if wh_resp.status_code == 200:
                wh_url = (wh_resp.json() or {}).get('url', '')
                diag['webhook_verified_in_paypal'] = True
                webhook_note = f'Webhook {webhook_id} verified ({wh_url or "active"}).'
            else:
                diag['webhook_verified_in_paypal'] = False
                webhook_note = f'Warning: Webhook ID {webhook_id} returned HTTP {wh_resp.status_code} on {env_mode}.'
        except requests.RequestException as exc:
            diag['webhook_verified_in_paypal'] = False
            webhook_note = f'OAuth succeeded; webhook check skipped ({type(exc).__name__}).'

    return (
        True,
        f'Connected to PayPal {env_mode.upper()} ({base_url}) • Currency: {currency} • {webhook_note}',
        diag,
    )


def create_paypal_order_v2(donation, request) -> dict:
    """
    Create a PayPal Orders v2 order on the server (intent=CAPTURE).
    Returns dict with order_id, approve_url, reference, amount, and currency.
    """
    from .models import PaymentIntegrationConfig

    config = PaymentIntegrationConfig.get_solo()
    if not config.is_paypal_active():
        raise PayPalError('PayPal checkout is currently disabled or missing API credentials.')

    currency = (donation.currency or '').upper()
    if currency not in PAYPAL_SUPPORTED_CURRENCIES:
        raise PayPalError('PayPal does not process KES directly. Please choose USD or EUR for PayPal, or use M-Pesa for KES.')

    amount_str = f'{_quantize_money(donation.amount):.2f}'
    token = get_paypal_access_token(config)
    base_url = config.get_callback_base_url(request=request)
    pending_path = reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference})
    return_url = f'{base_url.rstrip("/")}{pending_path}?gateway=paypal'
    cancel_url = f'{base_url.rstrip("/")}{pending_path}?gateway=paypal&cancelled=1'

    purpose = donation.dedicated_program.title if donation.dedicated_program else 'General Community Impact Fund'
    payload = {
        'intent': 'CAPTURE',
        'purchase_units': [{
            'reference_id': donation.transaction_reference,
            'custom_id': donation.transaction_reference,
            'invoice_id': donation.transaction_reference,
            'description': f'Beacons of Hope Donation — {purpose}'[:127],
            'amount': {
                'currency_code': currency,
                'value': amount_str,
            },
        }],
        'application_context': {
            'brand_name': (config.organization_legal_name or 'Beacons of Hope Network')[:127],
            'landing_page': 'NO_PREFERENCE',
            'shipping_preference': 'NO_SHIPPING',
            'user_action': 'PAY_NOW',
            'return_url': return_url,
            'cancel_url': cancel_url,
        },
    }

    url = f'{config.get_paypal_base_url()}/v2/checkout/orders'
    try:
        resp = requests.post(
            url,
            json=payload,
            headers={
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
                'PayPal-Request-Id': f'bohn-order-{donation.transaction_reference}',
                'Prefer': 'return=representation',
            },
            timeout=20,
        )
    except requests.RequestException as exc:
        raise PayPalError(f'Network error creating PayPal order: {type(exc).__name__}') from exc

    if resp.status_code not in (200, 201):
        snippet = (resp.text or '')[:300]
        logger.error('PayPal create order failed for %s: HTTP %s %s', donation.transaction_reference, resp.status_code, snippet)
        raise PayPalError(f'PayPal Order creation failed (HTTP {resp.status_code}): {snippet}')

    data = resp.json()
    order_id = _clean_text(data.get('id', ''))
    approve_url = next((link.get('href', '') for link in data.get('links', []) if link.get('rel') in ('approve', 'payer-action')), '')
    if not order_id:
        raise PayPalError('PayPal did not return a valid Order ID.')

    donation.gateway_session_id = order_id
    donation.paypal_order_id = order_id
    donation.save(update_fields=['gateway_session_id', 'paypal_order_id'])

    _log_audit(
        'PAYPAL_ORDER_CREATED',
        target_id=donation.transaction_reference,
        details=f'Created PayPal Orders v2 order {order_id} for {currency} {amount_str}',
        request=request,
        actor=donation.user,
    )

    return {
        'order_id': order_id,
        'approve_url': approve_url,
        'reference': donation.transaction_reference,
        'amount': amount_str,
        'currency': currency,
    }


def _settle_paypal_capture_verified(
    donation,
    capture_data: dict,
    *,
    order_id: str = '',
    payer_email: str = '',
    source: str = 'api_capture',
    request=None,
) -> tuple[bool, str, str, str]:
    """
    Single authoritative PayPal settlement routine.
    Marks Donation as COMPLETED (Paid) ONLY if capture status == COMPLETED AND
    amount + currency exactly match the server-side Donation record.
    Returns (ok, code, donor_message, technical_detail).
    """
    from .models import Donation
    from .mpesa import send_donation_fulfillment

    capture_id = _clean_text(capture_data.get('id', ''))
    capture_status = _clean_text(capture_data.get('status', '')).upper()
    amount_obj = capture_data.get('amount') or {}
    paid_raw = amount_obj.get('value')
    paid_curr = _clean_text(amount_obj.get('currency_code', '')).upper()

    if capture_status == 'PENDING':
        reason = ((capture_data.get('status_details') or {}).get('reason') or 'PENDING_REVIEW')
        return (
            False,
            'pending',
            'Your PayPal payment is being reviewed by PayPal. Your official receipt will be emailed automatically once cleared.',
            f'Capture {capture_id} is PENDING ({reason}).',
        )

    if capture_status != 'COMPLETED':
        reason = ((capture_data.get('status_details') or {}).get('reason') or capture_status or 'DECLINED')
        with transaction.atomic():
            d_locked = Donation.objects.select_for_update().get(pk=donation.pk)
            if d_locked.status == Donation.STATUS_PENDING:
                d_locked.status = Donation.STATUS_FAILED
                d_locked.failure_reason = f'PayPal capture not completed ({capture_status}: {reason})'
                d_locked.save(update_fields=['status', 'failure_reason'])
        _log_audit(
            'PAYPAL_CAPTURE_DENIED',
            target_id=donation.transaction_reference,
            details=f'PayPal capture {capture_id} ended with status={capture_status} ({reason}) via {source}',
            request=request,
            actor=donation.user,
        )
        return (
            False,
            'denied',
            'PayPal declined or could not complete this payment. No funds were captured — please try another funding source or payment method.',
            f'PayPal capture {capture_id} status={capture_status} ({reason})',
        )

    # Strict server-side amount & currency verification
    try:
        paid_val = _quantize_money(paid_raw)
        expected_val = _quantize_money(donation.amount)
    except (InvalidOperation, TypeError, ValueError):
        paid_val = Decimal('-1')
        expected_val = _quantize_money(donation.amount)

    expected_curr = (donation.currency or '').upper()
    if paid_val != expected_val or paid_curr != expected_curr:
        mismatch_detail = (
            f'PayPal amount/currency mismatch on {source}: '
            f'captured {paid_curr or "?"} {paid_raw} != expected {expected_curr} {expected_val:.2f} '
            f'(order={order_id or donation.paypal_order_id}, capture={capture_id})'
        )
        with transaction.atomic():
            d_locked = Donation.objects.select_for_update().get(pk=donation.pk)
            if d_locked.status != Donation.STATUS_COMPLETED:
                d_locked.status = Donation.STATUS_FAILED
                d_locked.failure_reason = mismatch_detail[:500]
                d_locked.save(update_fields=['status', 'failure_reason'])
        _log_audit(
            'PAYPAL_AMOUNT_MISMATCH',
            target_id=donation.transaction_reference,
            details=mismatch_detail,
            request=request,
            actor=donation.user,
        )
        _alert_admins('PayPal Amount/Currency Mismatch Alert', mismatch_detail)
        return (
            False,
            'amount_mismatch',
            'Payment verification failed because the PayPal amount or currency did not match your pledge. Our Finance team has been notified.',
            mismatch_detail,
        )

    # Verified COMPLETED + exact amount + exact currency -> atomically mark Paid
    newly_settled = False
    with transaction.atomic():
        d_locked = Donation.objects.select_for_update().get(pk=donation.pk)
        if d_locked.status == Donation.STATUS_COMPLETED:
            return True, 'paid', 'Payment already confirmed.', f'Capture {capture_id} already settled.'

        d_locked.status = Donation.STATUS_COMPLETED
        d_locked.confirmed_at = timezone.now()
        d_locked.failure_reason = ''
        if order_id:
            d_locked.paypal_order_id = order_id
            if not d_locked.gateway_session_id:
                d_locked.gateway_session_id = order_id
        if capture_id:
            d_locked.paypal_capture_id = capture_id
        if payer_email and '@' in payer_email:
            d_locked.paypal_payer_email = payer_email[:254]
        d_locked.assign_receipt_number(save=False)
        d_locked.save()
        donation = d_locked
        newly_settled = True

    if newly_settled:
        _log_audit(
            'PAYPAL_PAYMENT_COMPLETED',
            target_id=donation.transaction_reference,
            details=f'Verified PayPal payment ({expected_curr} {expected_val:.2f}) via {source}; capture={capture_id}; receipt={donation.receipt_number}',
            request=request,
            actor=donation.user,
        )
        send_donation_fulfillment(donation, request=request)

    return True, 'paid', 'Thank you! Your PayPal donation has been verified and confirmed.', f'Capture {capture_id} settled via {source}.'


def _extract_primary_capture(order_payload: dict) -> tuple[dict | None, str]:
    """Extract the first capture object and non-sensitive payer email from an Orders v2 payload."""
    payer_email = _clean_text(((order_payload.get('payer') or {}).get('email_address')) or '')
    units = order_payload.get('purchase_units') or []
    for unit in units:
        captures = ((unit.get('payments') or {}).get('captures')) or []
        if captures:
            return captures[0], payer_email
    return None, payer_email


def capture_paypal_order(order_id: str, *, reference: str = '', request=None) -> tuple[bool, str, str, str, object | None]:
    """
    Server-side capture of an approved PayPal Orders v2 order.
    Never trusts browser-sent amount, currency, or status.
    Returns (ok, code, donor_message, technical_detail, donation).
    """
    from .models import Donation, PaymentIntegrationConfig

    clean_order_id = _clean_text(order_id)
    clean_ref = _clean_text(reference)
    if not clean_order_id:
        return False, 'invalid_order', 'Missing PayPal order identifier.', 'Empty order_id in capture request.', None

    qs = Donation.objects.filter(payment_method=Donation.PAYPAL, is_deleted=False)
    donation = qs.filter(paypal_order_id=clean_order_id).first() or qs.filter(gateway_session_id=clean_order_id).first()
    if not donation and clean_ref:
        candidate = qs.filter(transaction_reference=clean_ref).first()
        if candidate and (not candidate.paypal_order_id or candidate.paypal_order_id == clean_order_id):
            donation = candidate

    if not donation:
        return (
            False,
            'not_found',
            'We could not find the matching donation pledge for this PayPal order.',
            f'No Donation found for PayPal order_id={clean_order_id} ref={clean_ref}',
            None,
        )

    # Prevent cross-reference spoofing
    if clean_ref and donation.transaction_reference != clean_ref:
        return (
            False,
            'mismatch',
            'Order verification failed. Please start a fresh donation.',
            f'Reference mismatch: order {clean_order_id} belongs to {donation.transaction_reference}, not {clean_ref}',
            donation,
        )

    if donation.status == Donation.STATUS_COMPLETED:
        return True, 'paid', 'Your PayPal donation is already confirmed.', 'Already settled.', donation

    config = PaymentIntegrationConfig.get_solo()
    try:
        token = get_paypal_access_token(config)
    except PayPalError as exc:
        return False, 'config_error', FRIENDLY_PAYPAL_DONOR_ERROR, str(exc), donation

    url = f'{config.get_paypal_base_url()}/v2/checkout/orders/{clean_order_id}/capture'
    try:
        resp = requests.post(
            url,
            json={},
            headers={
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
                'PayPal-Request-Id': f'bohn-capture-{clean_order_id}',
                'Prefer': 'return=representation',
            },
            timeout=20,
        )
    except requests.RequestException as exc:
        logger.error('Network error capturing PayPal order %s: %s', clean_order_id, type(exc).__name__)
        return (
            False,
            'network_error',
            'We could not reach PayPal to finalize your donation. Your status will be checked automatically — please do not pay twice.',
            f'PayPal capture network error: {type(exc).__name__}',
            donation,
        )

    try:
        data = resp.json() if resp.content else {}
    except ValueError:
        data = {'raw_text': (resp.text or '')[:250]}

    # Handle already-captured order idempotently by fetching order details from PayPal
    if resp.status_code == 422:
        issue = ''
        details_list = data.get('details') if isinstance(data, dict) else []
        if details_list and isinstance(details_list, list):
            issue = str(details_list[0].get('issue') or '')
        if issue == 'ORDER_ALREADY_CAPTURED':
            status_val, note = recheck_paypal_order(donation, request=request)
            donation.refresh_from_db()
            if donation.status == Donation.STATUS_COMPLETED:
                return True, 'paid', 'Your PayPal donation has been verified and confirmed.', note, donation
            return False, 'already_captured', FRIENDLY_PAYPAL_DONOR_ERROR, note, donation

        if issue == 'INSTRUMENT_DECLINED':
            donation.status = Donation.STATUS_FAILED
            donation.failure_reason = f'PayPal capture declined: {issue}'
            donation.save(update_fields=['status', 'failure_reason'])
            _log_audit('PAYPAL_CAPTURE_DENIED', target_id=donation.transaction_reference, details=f'PayPal capture 422 {issue}', request=request)
            return (
                False,
                'instrument_declined',
                'Your PayPal funding source was declined. Please choose another payment method in PayPal or try again.',
                f'PayPal 422 {issue}: {str(data)[:250]}',
                donation,
            )

    if resp.status_code not in (200, 201):
        tech = f'PayPal capture failed (HTTP {resp.status_code}): {str(data)[:280]}'
        logger.error('PayPal capture error for %s (%s): %s', donation.transaction_reference, clean_order_id, tech)
        donation.status = Donation.STATUS_FAILED
        donation.failure_reason = tech[:500]
        donation.save(update_fields=['status', 'failure_reason'])
        _log_audit('PAYPAL_CAPTURE_FAILED', target_id=donation.transaction_reference, details=tech, request=request)
        return False, 'capture_failed', FRIENDLY_PAYPAL_DONOR_ERROR, tech, donation

    capture_obj, payer_email = _extract_primary_capture(data)
    if not capture_obj:
        tech = f'PayPal capture response missing capture details (order_status={data.get("status")})'
        logger.error('PayPal capture missing capture object for %s: %s', clean_order_id, tech)
        return False, 'capture_incomplete', FRIENDLY_PAYPAL_DONOR_ERROR, tech, donation

    ok, code, msg, detail = _settle_paypal_capture_verified(
        donation,
        capture_obj,
        order_id=clean_order_id,
        payer_email=payer_email,
        source='orders_v2_capture',
        request=request,
    )
    donation.refresh_from_db()
    return ok, code, msg, detail, donation


def cancel_paypal_order(*, order_id: str = '', reference: str = '', request=None) -> tuple[bool, str, object | None]:
    """Record clean donor-initiated PayPal checkout cancellation without touching completed donations."""
    from .models import Donation

    clean_order_id = _clean_text(order_id)
    clean_ref = _clean_text(reference)
    qs = Donation.objects.filter(payment_method=Donation.PAYPAL, is_deleted=False)
    donation = None
    if clean_order_id:
        donation = qs.filter(paypal_order_id=clean_order_id).first() or qs.filter(gateway_session_id=clean_order_id).first()
    if not donation and clean_ref:
        donation = qs.filter(transaction_reference=clean_ref).first()
    if not donation:
        return False, 'Matching PayPal pledge not found.', None

    if donation.status == Donation.STATUS_COMPLETED:
        return True, 'This donation was already completed.', donation

    if donation.status == Donation.STATUS_PENDING:
        donation.status = Donation.STATUS_FAILED
        donation.failure_reason = 'Checkout cancelled by donor before PayPal capture.'
        donation.save(update_fields=['status', 'failure_reason'])
        _log_audit(
            'PAYPAL_ORDER_CANCELLED',
            target_id=donation.transaction_reference,
            details=f'Donor cancelled PayPal checkout (order={clean_order_id or donation.paypal_order_id})',
            request=request,
            actor=donation.user,
        )
    return True, 'PayPal checkout was cancelled. No funds were captured.', donation


def recheck_paypal_order(donation, request=None) -> tuple[str, str]:
    """
    Fallback pending-order reconciliation against PayPal GET /v2/checkout/orders/{order_id}.
    - If APPROVED -> automatically triggers server-side capture.
    - If COMPLETED -> verifies capture amount/currency and settles idempotently.
    - If VOIDED / DECLINED -> marks failed.
    """
    from .models import Donation, PaymentIntegrationConfig

    if donation.status == Donation.STATUS_COMPLETED:
        return donation.status, 'Already confirmed.'

    order_id = _clean_text(donation.paypal_order_id or donation.gateway_session_id)
    if not order_id:
        return donation.status, 'No PayPal order ID stored on donation.'

    # Skip subscription IDs (handled by subscription status check)
    if order_id.startswith('I-'):
        ok, code, msg, detail, _ = activate_paypal_subscription(order_id, donation=donation, request=request)
        donation.refresh_from_db()
        return donation.status, detail or msg

    config = PaymentIntegrationConfig.get_solo()
    try:
        token = get_paypal_access_token(config)
        resp = requests.get(
            f'{config.get_paypal_base_url()}/v2/checkout/orders/{order_id}',
            headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json'},
            timeout=15,
        )
    except (PayPalError, requests.RequestException) as exc:
        logger.warning('PayPal order recheck error (%s): %s', order_id, exc)
        return donation.status, f'PayPal recheck error: {exc}'

    if resp.status_code != 200:
        return donation.status, f'PayPal order lookup returned HTTP {resp.status_code}.'

    data = resp.json() if resp.content else {}
    order_status = _clean_text(data.get('status', '')).upper()

    if order_status == 'APPROVED':
        ok, code, msg, detail, _ = capture_paypal_order(order_id, reference=donation.transaction_reference, request=request)
        donation.refresh_from_db()
        return donation.status, detail or msg

    if order_status == 'COMPLETED':
        capture_obj, payer_email = _extract_primary_capture(data)
        if capture_obj:
            ok, code, msg, detail = _settle_paypal_capture_verified(
                donation,
                capture_obj,
                order_id=order_id,
                payer_email=payer_email,
                source='orders_v2_recheck',
                request=request,
            )
            donation.refresh_from_db()
            return donation.status, detail or msg
        return donation.status, 'PayPal order COMPLETED but capture details missing.'

    if order_status in ('VOIDED', 'DECLINED'):
        donation.status = Donation.STATUS_FAILED
        donation.failure_reason = f'PayPal order status: {order_status}'
        donation.save(update_fields=['status', 'failure_reason'])
        return donation.status, donation.failure_reason

    return donation.status, f'PayPal order status is still {order_status or "CREATED"}.'


# ==============================================================================
# OPTIONAL MONTHLY GIVING VIA PAYPAL SUBSCRIPTIONS v1 API
# ==============================================================================

def _get_or_create_paypal_product_id(config, token: str) -> str:
    env_mode = config.get_paypal_environment()
    cache_key = f'bohn:paypal_product_id:{env_mode}:{config.get_paypal_client_id()[:12]}'
    cached = cache.get(cache_key)
    if cached:
        return cached

    resp = requests.post(
        f'{config.get_paypal_base_url()}/v1/catalogs/products',
        json={
            'name': (config.organization_legal_name or 'Beacons of Hope Network')[:120] + ' Monthly Giving',
            'description': 'Monthly sustaining charitable contributions to Beacons of Hope Network.',
            'type': 'SERVICE',
            'category': 'CHARITY',
        },
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'PayPal-Request-Id': f'bohn-prod-{env_mode}',
        },
        timeout=15,
    )
    if resp.status_code not in (200, 201):
        raise PayPalError(f'PayPal product creation failed (HTTP {resp.status_code}): {(resp.text or "")[:200]}')
    prod_id = _clean_text(resp.json().get('id', ''))
    if not prod_id:
        raise PayPalError('PayPal did not return a catalog product ID.')
    cache.set(cache_key, prod_id, 86400 * 30)
    return prod_id


def _get_or_create_paypal_monthly_plan_id(config, token: str, currency: str, amount_str: str) -> str:
    env_mode = config.get_paypal_environment()
    cache_key = f'bohn:paypal_plan:{env_mode}:{currency}:{amount_str}:{config.get_paypal_client_id()[:12]}'
    cached = cache.get(cache_key)
    if cached:
        return cached

    product_id = _get_or_create_paypal_product_id(config, token)
    resp = requests.post(
        f'{config.get_paypal_base_url()}/v1/billing/plans',
        json={
            'product_id': product_id,
            'name': f'Beacons of Hope Monthly Gift ({currency} {amount_str})',
            'description': f'Monthly recurring charitable gift of {currency} {amount_str}',
            'status': 'ACTIVE',
            'billing_cycles': [{
                'frequency': {'interval_unit': 'MONTH', 'interval_count': 1},
                'tenure_type': 'REGULAR',
                'sequence': 1,
                'total_cycles': 0,
                'pricing_scheme': {
                    'fixed_price': {'value': amount_str, 'currency_code': currency},
                },
            }],
            'payment_preferences': {
                'auto_bill_outstanding': True,
                'payment_failure_threshold': 3,
            },
        },
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'PayPal-Request-Id': f'bohn-plan-{env_mode}-{currency}-{amount_str.replace(".", "_")}',
        },
        timeout=15,
    )
    if resp.status_code not in (200, 201):
        raise PayPalError(f'PayPal billing plan creation failed (HTTP {resp.status_code}): {(resp.text or "")[:200]}')
    plan_id = _clean_text(resp.json().get('id', ''))
    if not plan_id:
        raise PayPalError('PayPal did not return a billing plan ID.')
    cache.set(cache_key, plan_id, 86400 * 30)
    return plan_id


def create_paypal_subscription(plan, donation, request) -> dict:
    """Create a PayPal Subscriptions v1 monthly recurring giving subscription."""
    from .models import PaymentIntegrationConfig

    config = PaymentIntegrationConfig.get_solo()
    if not config.is_paypal_active():
        raise PayPalError('PayPal subscriptions are currently disabled or missing API credentials.')

    currency = (donation.currency or '').upper()
    if currency not in PAYPAL_SUPPORTED_CURRENCIES:
        raise PayPalError('PayPal monthly subscriptions require USD or EUR (KES is not supported by PayPal).')

    amount_str = f'{_quantize_money(donation.amount):.2f}'
    token = get_paypal_access_token(config)
    paypal_plan_id = _get_or_create_paypal_monthly_plan_id(config, token, currency, amount_str)

    base_url = config.get_callback_base_url(request=request)
    pending_path = reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference})
    return_url = f'{base_url.rstrip("/")}{pending_path}?gateway=paypal&subscription=1'
    cancel_url = f'{base_url.rstrip("/")}{pending_path}?gateway=paypal&cancelled=1'

    resp = requests.post(
        f'{config.get_paypal_base_url()}/v1/billing/subscriptions',
        json={
            'plan_id': paypal_plan_id,
            'custom_id': donation.transaction_reference,
            'subscriber': {
                'name': {'given_name': (donation.donor_name or 'Donor')[:140]},
                'email_address': donation.donor_email,
            },
            'application_context': {
                'brand_name': (config.organization_legal_name or 'Beacons of Hope Network')[:127],
                'shipping_preference': 'NO_SHIPPING',
                'user_action': 'SUBSCRIBE_NOW',
                'return_url': return_url,
                'cancel_url': cancel_url,
            },
        },
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'PayPal-Request-Id': f'bohn-sub-{donation.transaction_reference}',
        },
        timeout=20,
    )
    if resp.status_code not in (200, 201):
        raise PayPalError(f'PayPal subscription creation failed (HTTP {resp.status_code}): {(resp.text or "")[:250]}')

    data = resp.json()
    sub_id = _clean_text(data.get('id', ''))
    approve_url = next((l.get('href', '') for l in data.get('links', []) if l.get('rel') == 'approve'), '')
    if not sub_id:
        raise PayPalError('PayPal did not return a valid Subscription ID.')

    plan.paypal_plan_id = paypal_plan_id
    plan.paypal_subscription_id = sub_id
    plan.save(update_fields=['paypal_plan_id', 'paypal_subscription_id'])

    donation.gateway_session_id = sub_id
    donation.paypal_order_id = sub_id
    donation.save(update_fields=['gateway_session_id', 'paypal_order_id'])

    _log_audit(
        'PAYPAL_SUBSCRIPTION_CREATED',
        target_model='RecurringDonationPlan',
        target_id=str(plan.pk),
        details=f'Created PayPal monthly subscription {sub_id} ({currency} {amount_str}/mo, plan={paypal_plan_id})',
        request=request,
        actor=donation.user,
    )

    return {
        'subscription_id': sub_id,
        'plan_id': paypal_plan_id,
        'approve_url': approve_url,
        'reference': donation.transaction_reference,
        'amount': amount_str,
        'currency': currency,
    }


def activate_paypal_subscription(subscription_id: str, *, donation=None, request=None) -> tuple[bool, str, str, str, object | None]:
    """Server-side verification of an approved PayPal Subscription via GET /v1/billing/subscriptions/{id}."""
    from .models import Donation, PaymentIntegrationConfig, RecurringDonationPlan
    from .mpesa import send_donation_fulfillment

    clean_sub_id = _clean_text(subscription_id)
    if not clean_sub_id:
        return False, 'invalid_subscription', 'Missing PayPal subscription ID.', 'Empty subscription_id.', None

    plan = RecurringDonationPlan.objects.filter(paypal_subscription_id=clean_sub_id).first()
    if donation is None:
        donation = (
            Donation.objects.filter(paypal_order_id=clean_sub_id, is_deleted=False).first()
            or Donation.objects.filter(gateway_session_id=clean_sub_id, is_deleted=False).first()
            or (plan.donations.order_by('-created_at').first() if plan else None)
        )
    if not donation:
        return False, 'not_found', 'Matching monthly gift record not found.', f'Unknown subscription {clean_sub_id}', None

    config = PaymentIntegrationConfig.get_solo()
    try:
        token = get_paypal_access_token(config)
        resp = requests.get(
            f'{config.get_paypal_base_url()}/v1/billing/subscriptions/{clean_sub_id}',
            headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json'},
            timeout=15,
        )
    except (PayPalError, requests.RequestException) as exc:
        return False, 'network_error', FRIENDLY_PAYPAL_DONOR_ERROR, f'PayPal subscription lookup error: {exc}', donation

    if resp.status_code != 200:
        return False, 'lookup_failed', FRIENDLY_PAYPAL_DONOR_ERROR, f'PayPal subscription lookup HTTP {resp.status_code}', donation

    data = resp.json()
    sub_status = _clean_text(data.get('status', '')).upper()
    billing_info = data.get('billing_info') or {}
    last_payment = billing_info.get('last_payment') or {}
    last_amt = last_payment.get('amount') or {}

    if sub_status == 'ACTIVE':
        if plan:
            plan.status = RecurringDonationPlan.STATUS_ACTIVE
            plan.last_paid_at = timezone.now()
            plan.next_due_date = timezone.localdate() + timedelta(days=30)
            plan.save(update_fields=['status', 'last_paid_at', 'next_due_date'])

        # Settle initial donation ONLY if PayPal confirms last_payment amount & currency match
        if last_amt.get('value') and donation.status != Donation.STATUS_COMPLETED:
            paid_val = _quantize_money(last_amt.get('value'))
            paid_curr = _clean_text(last_amt.get('currency_code', '')).upper()
            if paid_val == _quantize_money(donation.amount) and paid_curr == donation.currency.upper():
                with transaction.atomic():
                    d_locked = Donation.objects.select_for_update().get(pk=donation.pk)
                    if d_locked.status != Donation.STATUS_COMPLETED:
                        d_locked.status = Donation.STATUS_COMPLETED
                        d_locked.confirmed_at = timezone.now()
                        d_locked.paypal_capture_id = f'SUB-{clean_sub_id}'[:120]
                        d_locked.assign_receipt_number(save=False)
                        d_locked.save()
                        donation = d_locked
                send_donation_fulfillment(donation, request=request)
                _log_audit(
                    'PAYPAL_SUBSCRIPTION_ACTIVATED',
                    target_id=donation.transaction_reference,
                    details=f'PayPal monthly subscription {clean_sub_id} ACTIVE and initial gift verified.',
                    request=request,
                    actor=donation.user,
                )
                return True, 'paid', 'Your PayPal monthly giving subscription is now active and your first gift is confirmed!', f'Subscription {clean_sub_id} ACTIVE', donation

        return (
            True,
            'subscription_active',
            'Your PayPal monthly giving subscription is active! Your receipt will arrive automatically as soon as the first charge clears.',
            f'Subscription {clean_sub_id} status=ACTIVE (awaiting PAYMENT.SALE.COMPLETED webhook)',
            donation,
        )

    if sub_status in ('CANCELLED', 'EXPIRED', 'SUSPENDED'):
        if plan:
            plan.status = RecurringDonationPlan.STATUS_PAUSED if sub_status == 'SUSPENDED' else RecurringDonationPlan.STATUS_CANCELLED
            plan.save(update_fields=['status'])
        if donation.status == Donation.STATUS_PENDING:
            donation.status = Donation.STATUS_FAILED
            donation.failure_reason = f'PayPal subscription status: {sub_status}'
            donation.save(update_fields=['status', 'failure_reason'])
        return False, 'cancelled', 'This PayPal monthly subscription was not activated.', f'Subscription {clean_sub_id} status={sub_status}', donation

    return False, 'pending', 'Waiting for PayPal subscription activation...', f'Subscription {clean_sub_id} status={sub_status}', donation


def sync_paypal_subscription_action(plan, action: str) -> tuple[bool, str]:
    """Sync donor Pause / Resume / Cancel action with PayPal Subscriptions API when applicable."""
    sub_id = _clean_text(getattr(plan, 'paypal_subscription_id', ''))
    if not sub_id:
        return True, 'No external PayPal subscription linked.'

    from .models import PaymentIntegrationConfig

    endpoint_map = {
        'pause': ('suspend', 'Paused by donor in My Donations'),
        'resume': ('activate', 'Resumed by donor in My Donations'),
        'cancel': ('cancel', 'Cancelled by donor in My Donations'),
    }
    if action not in endpoint_map:
        return False, 'Unsupported action.'

    pp_op, reason_text = endpoint_map[action]
    config = PaymentIntegrationConfig.get_solo()
    try:
        token = get_paypal_access_token(config)
        resp = requests.post(
            f'{config.get_paypal_base_url()}/v1/billing/subscriptions/{sub_id}/{pp_op}',
            json={'reason': reason_text},
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            timeout=15,
        )
        if resp.status_code in (200, 204):
            return True, f'Synced {pp_op} with PayPal subscription {sub_id}.'
        return False, f'PayPal returned HTTP {resp.status_code} for subscription {pp_op}.'
    except (PayPalError, requests.RequestException) as exc:
        logger.warning('PayPal subscription sync failed (%s %s): %s', pp_op, sub_id, exc)
        return False, f'Could not reach PayPal to sync {pp_op}: {exc}'


# ==============================================================================
# WEBHOOK SIGNATURE VERIFICATION & IDEMPOTENT EVENT HANDLER
# ==============================================================================

def verify_paypal_webhook_signature(config, headers: dict, payload: dict) -> bool:
    """
    Cryptographically verify incoming PayPal webhook via PayPal's
    /v1/notifications/verify-webhook-signature API.
    Rejects missing headers, untrusted cert_url domains, or unconfigured webhook IDs.
    """
    webhook_id = _clean_text(config.get_paypal_webhook_id())
    if not webhook_id:
        return False

    required = (
        'PAYPAL-AUTH-ALGO',
        'PAYPAL-CERT-URL',
        'PAYPAL-TRANSMISSION-ID',
        'PAYPAL-TRANSMISSION-SIG',
        'PAYPAL-TRANSMISSION-TIME',
    )
    cleaned_headers = {k: _clean_text(headers.get(k, '')) for k in required}
    if any(not cleaned_headers[k] for k in required):
        return False

    cert_url = cleaned_headers['PAYPAL-CERT-URL']
    if not any(cert_url.startswith(prefix) for prefix in _TRUSTED_CERT_PREFIXES):
        logger.warning('Rejected PayPal webhook with untrusted cert_url host.')
        return False

    try:
        token = get_paypal_access_token(config)
    except Exception:
        return False

    verify_payload = {
        'auth_algo': cleaned_headers['PAYPAL-AUTH-ALGO'],
        'cert_url': cert_url,
        'transmission_id': cleaned_headers['PAYPAL-TRANSMISSION-ID'],
        'transmission_sig': cleaned_headers['PAYPAL-TRANSMISSION-SIG'],
        'transmission_time': cleaned_headers['PAYPAL-TRANSMISSION-TIME'],
        'webhook_id': webhook_id,
        'webhook_event': payload,
    }
    url = f'{config.get_paypal_base_url()}/v1/notifications/verify-webhook-signature'
    try:
        resp = requests.post(
            url,
            json=verify_payload,
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            timeout=15,
        )
        return resp.status_code == 200 and resp.json().get('verification_status') == 'SUCCESS'
    except Exception as exc:
        logger.warning('PayPal webhook signature verification error: %s', exc)
        return False


def _find_donation_for_paypal_resource(resource: dict):
    from .models import Donation

    ref = _clean_text(resource.get('custom_id') or resource.get('invoice_id') or '')
    supp = (resource.get('supplementary_data') or {}).get('related_ids') or {}
    order_id = _clean_text(supp.get('order_id') or '')
    capture_id = _clean_text(resource.get('id') or '')
    billing_agreement_id = _clean_text(resource.get('billing_agreement_id') or '')

    qs = Donation.objects.filter(payment_method=Donation.PAYPAL, is_deleted=False)
    for lookup in (
        {'transaction_reference': ref} if ref else None,
        {'paypal_order_id': order_id} if order_id else None,
        {'gateway_session_id': order_id} if order_id else None,
        {'paypal_capture_id': capture_id} if capture_id else None,
        {'gateway_session_id': capture_id} if capture_id else None,
        {'paypal_order_id': billing_agreement_id} if billing_agreement_id else None,
    ):
        if lookup:
            found = qs.filter(**lookup).first()
            if found:
                return found, ref, order_id, capture_id
    return None, ref, order_id, capture_id


def process_paypal_webhook(
    payload: dict,
    headers: dict,
    source_ip: str = '',
    request=None,
    verify_fn=None,
) -> tuple[bool, str]:
    """
    Verify PayPal webhook signature, deduplicate by event_id, and process:
    - PAYMENT.CAPTURE.COMPLETED
    - PAYMENT.CAPTURE.DENIED / PAYMENT.CAPTURE.DECLINED
    - PAYMENT.CAPTURE.REFUNDED / PAYMENT.CAPTURE.REVERSED
    - BILLING.SUBSCRIPTION.ACTIVATED / CANCELLED / SUSPENDED / PAYMENT.FAILED
    - PAYMENT.SALE.COMPLETED (recurring monthly PayPal charges)
    """
    from .models import Donation, PaymentIntegrationConfig, PaymentWebhookLog, RecurringDonationPlan
    from .mpesa import send_donation_fulfillment

    config = PaymentIntegrationConfig.get_solo()
    verifier = verify_fn or verify_paypal_webhook_signature
    verified = bool(verifier(config, headers, payload))

    event_id = _clean_text(payload.get('id', ''))[:120]
    event_type = _clean_text(payload.get('event_type', '')).upper()
    resource = payload.get('resource') if isinstance(payload.get('resource'), dict) else {}
    ref_hint = _clean_text(
        resource.get('custom_id')
        or resource.get('invoice_id')
        or ((resource.get('supplementary_data') or {}).get('related_ids') or {}).get('order_id')
        or resource.get('id')
        or ''
    )[:120]

    if not verified:
        PaymentWebhookLog.objects.create(
            provider='paypal',
            event_id=event_id,
            source_ip=source_ip[:45],
            verified=False,
            reference=ref_hint,
            payload=payload,
            status_note='Rejected: PayPal signature verification failed',
        )
        _log_audit(
            'PAYPAL_WEBHOOK_FORGED',
            target_model='PaymentWebhookLog',
            target_id=event_id or ref_hint,
            details=f'Rejected unverified PayPal webhook ({event_type or "unknown"}) from IP {source_ip}',
            request=request,
        )
        return False, 'Invalid PayPal webhook signature.'

    # Idempotent duplicate webhook detection by verified event_id
    if event_id and PaymentWebhookLog.objects.filter(
        provider='paypal',
        verified=True,
        event_id=event_id,
    ).exists():
        return True, f'Duplicate PayPal webhook event {event_id} ignored (idempotent).'

    log = PaymentWebhookLog.objects.create(
        provider='paypal',
        event_id=event_id,
        source_ip=source_ip[:45],
        verified=True,
        reference=ref_hint,
        payload=payload,
        status_note=f'Verified event {event_type}',
    )

    # 1. PAYMENT.CAPTURE.COMPLETED
    if event_type == 'PAYMENT.CAPTURE.COMPLETED':
        donation, ref, order_id, capture_id = _find_donation_for_paypal_resource(resource)
        if not donation:
            log.status_note = 'No matching Donation record found.'
            log.save(update_fields=['status_note'])
            return False, 'Donation not found.'

        capture_for_settlement = dict(resource)
        capture_for_settlement.setdefault('status', 'COMPLETED')
        ok, code, msg, detail = _settle_paypal_capture_verified(
            donation,
            capture_for_settlement,
            order_id=order_id,
            source='paypal_webhook',
            request=request,
        )
        log.status_note = (detail or msg)[:255]
        log.save(update_fields=['status_note'])
        return ok, (detail or msg)

    # 2. PAYMENT.CAPTURE.DENIED / DECLINED
    if event_type in ('PAYMENT.CAPTURE.DENIED', 'PAYMENT.CAPTURE.DECLINED'):
        donation, _, _, capture_id = _find_donation_for_paypal_resource(resource)
        if donation and donation.status == Donation.STATUS_PENDING:
            donation.status = Donation.STATUS_FAILED
            donation.failure_reason = f'PayPal capture declined ({event_type})'
            donation.save(update_fields=['status', 'failure_reason'])
            _log_audit(
                'PAYPAL_CAPTURE_DENIED',
                target_id=donation.transaction_reference,
                details=f'Webhook {event_type} for capture={capture_id}',
                request=request,
                actor=donation.user,
            )
            _alert_admins('PayPal Payment Declined', f'Donation {donation.transaction_reference} declined via {event_type}.')
        log.status_note = f'Recorded {event_type}'
        log.save(update_fields=['status_note'])
        return True, log.status_note

    # 3. PAYMENT.CAPTURE.REFUNDED / REVERSED
    if event_type in ('PAYMENT.CAPTURE.REFUNDED', 'PAYMENT.CAPTURE.REVERSED'):
        donation = None
        # Refund resource often links back to capture via links[].rel == 'up' or custom_id/invoice_id
        donation, _, _, refund_id = _find_donation_for_paypal_resource(resource)
        if not donation:
            for lnk in resource.get('links') or []:
                href = str(lnk.get('href') or '')
                if lnk.get('rel') == 'up' and '/captures/' in href:
                    cap_id = href.rsplit('/captures/', 1)[-1].split('?')[0].strip()
                    if cap_id:
                        donation = Donation.objects.filter(paypal_capture_id=cap_id, is_deleted=False).first()
                        if donation:
                            break
        if donation:
            with transaction.atomic():
                d_locked = Donation.objects.select_for_update().get(pk=donation.pk)
                if d_locked.status != Donation.STATUS_REFUNDED:
                    d_locked.status = Donation.STATUS_REFUNDED
                    d_locked.failure_reason = f'PayPal refund/reversal processed ({event_type}: {refund_id})'
                    d_locked.save(update_fields=['status', 'failure_reason'])
            _log_audit(
                'PAYPAL_PAYMENT_REFUNDED',
                target_id=donation.transaction_reference,
                details=f'Donation marked Refunded via {event_type} (refund_id={refund_id})',
                request=request,
                actor=donation.user,
            )
            _alert_admins(
                'PayPal Donation Refunded',
                f'Donation {donation.transaction_reference} ({donation.currency} {donation.amount}) was marked Refunded via {event_type}.',
            )
            log.status_note = f'Donation {donation.transaction_reference} marked Refunded ({event_type}).'
        else:
            log.status_note = f'Refund webhook {event_type} logged (no matching donation).'
        log.save(update_fields=['status_note'])
        return True, log.status_note

    # 4. PayPal Subscriptions lifecycle & monthly renewal charges
    if event_type == 'BILLING.SUBSCRIPTION.ACTIVATED':
        sub_id = _clean_text(resource.get('id', ''))
        plan = RecurringDonationPlan.objects.filter(paypal_subscription_id=sub_id).first()
        if plan:
            plan.status = RecurringDonationPlan.STATUS_ACTIVE
            plan.save(update_fields=['status'])
            _log_audit('PAYPAL_SUBSCRIPTION_ACTIVATED', target_model='RecurringDonationPlan', target_id=str(plan.pk), details=f'Subscription {sub_id} activated via webhook', request=request)
        log.status_note = f'Subscription {sub_id} activated.'
        log.save(update_fields=['status_note'])
        return True, log.status_note

    if event_type in ('BILLING.SUBSCRIPTION.CANCELLED', 'BILLING.SUBSCRIPTION.SUSPENDED', 'BILLING.SUBSCRIPTION.EXPIRED'):
        sub_id = _clean_text(resource.get('id', ''))
        plan = RecurringDonationPlan.objects.filter(paypal_subscription_id=sub_id).first()
        if plan:
            plan.status = (
                RecurringDonationPlan.STATUS_PAUSED
                if event_type == 'BILLING.SUBSCRIPTION.SUSPENDED'
                else RecurringDonationPlan.STATUS_CANCELLED
            )
            plan.save(update_fields=['status'])
            _log_audit('PAYPAL_SUBSCRIPTION_UPDATED', target_model='RecurringDonationPlan', target_id=str(plan.pk), details=f'Subscription {sub_id} updated via {event_type}', request=request)
        log.status_note = f'Subscription {sub_id} updated ({event_type}).'
        log.save(update_fields=['status_note'])
        return True, log.status_note

    if event_type == 'BILLING.SUBSCRIPTION.PAYMENT.FAILED':
        sub_id = _clean_text(resource.get('id', ''))
        _alert_admins('PayPal Monthly Subscription Payment Failed', f'Subscription {sub_id} had a failed renewal charge.')
        log.status_note = f'Subscription payment failure alerted ({sub_id}).'
        log.save(update_fields=['status_note'])
        return True, log.status_note

    if event_type == 'PAYMENT.SALE.COMPLETED':
        sub_id = _clean_text(resource.get('billing_agreement_id', ''))
        sale_id = _clean_text(resource.get('id', ''))
        amt_obj = resource.get('amount') or {}
        paid_raw = amt_obj.get('total') or amt_obj.get('value')
        paid_curr = _clean_text(amt_obj.get('currency') or amt_obj.get('currency_code') or '').upper()
        plan = RecurringDonationPlan.objects.filter(paypal_subscription_id=sub_id).first() if sub_id else None
        if plan and sale_id:
            if Donation.objects.filter(paypal_capture_id=sale_id, is_deleted=False).exists():
                log.status_note = f'Subscription sale {sale_id} already recorded.'
                log.save(update_fields=['status_note'])
                return True, log.status_note
            try:
                paid_val = _quantize_money(paid_raw)
            except (InvalidOperation, TypeError, ValueError):
                log.status_note = f'Invalid sale amount on {sale_id}.'
                log.save(update_fields=['status_note'])
                return False, log.status_note
            if paid_val != _quantize_money(plan.amount) or (paid_curr and paid_curr != plan.currency.upper()):
                msg = f'PayPal subscription sale mismatch ({paid_curr} {paid_val} != {plan.currency} {plan.amount})'
                _alert_admins('PayPal Subscription Amount Mismatch', msg)
                log.status_note = msg[:255]
                log.save(update_fields=['status_note'])
                return False, msg

            # Settle existing initial pending donation if present, else create a new monthly cycle Donation
            with transaction.atomic():
                existing_pending = (
                    Donation.objects.select_for_update()
                    .filter(recurring_plan=plan, status=Donation.STATUS_PENDING, is_deleted=False)
                    .order_by('created_at')
                    .first()
                )
                if existing_pending:
                    d_obj = existing_pending
                else:
                    d_obj = Donation(
                        user=plan.user,
                        donor_name=plan.donor_name,
                        donor_email=plan.donor_email,
                        donor_country=plan.donor_country,
                        amount=plan.amount,
                        currency=plan.currency,
                        frequency=Donation.MONTHLY,
                        payment_method=Donation.PAYPAL,
                        dedicated_program=plan.dedicated_program,
                        recurring_plan=plan,
                    )
                d_obj.status = Donation.STATUS_COMPLETED
                d_obj.confirmed_at = timezone.now()
                d_obj.paypal_order_id = sub_id
                d_obj.gateway_session_id = sub_id
                d_obj.paypal_capture_id = sale_id
                d_obj.assign_receipt_number(save=False)
                d_obj.save()

                plan.status = RecurringDonationPlan.STATUS_ACTIVE
                plan.last_paid_at = timezone.now()
                plan.next_due_date = timezone.localdate() + timedelta(days=30)
                plan.save(update_fields=['status', 'last_paid_at', 'next_due_date'])

            send_donation_fulfillment(d_obj, request=request)
            _log_audit(
                'PAYPAL_SUBSCRIPTION_PAYMENT_COMPLETED',
                target_id=d_obj.transaction_reference,
                details=f'Recorded monthly PayPal gift ({plan.currency} {plan.amount}) sale={sale_id} receipt={d_obj.receipt_number}',
                request=request,
                actor=plan.user,
            )
            log.status_note = f'Monthly subscription sale {sale_id} settled ({d_obj.receipt_number}).'
            log.save(update_fields=['status_note'])
            return True, log.status_note

    return True, f'Processed PayPal event {event_type}.'

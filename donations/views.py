import csv
import json
import logging
import secrets
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

import openpyxl
from openpyxl.styles import Font, PatternFill
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import DetailView, ListView
from django_ratelimit.decorators import ratelimit

from accounts.mixins import admin_required, approved_user_required
from core.models import AuditLog
from notifications.models import Notification
from programs.models import Program
from .forms import DonationForm, TransparencyDocumentForm
from .gateways import (
    GatewayError,
    create_paypal_order,
    process_paypal_webhook,
)
from .models import (
    Donation,
    MpesaTransaction,
    PaymentIntegrationConfig,
    RecurringDonationPlan,
    TransparencyDocument,
)
from .mpesa import (
    DarajaError,
    FRIENDLY_DONOR_PAYMENT_ERROR,
    friendly_donor_stk_error_with_code,
    initiate_stk_push,
    mark_stk_initiation_failed,
    mask_phone_number,
    normalize_kenyan_phone,
    process_stk_callback,
    query_stk_status,
    send_donation_fulfillment,
)
from .paypal import (
    FRIENDLY_PAYPAL_DONOR_ERROR,
    PayPalError,
    activate_paypal_subscription,
    cancel_paypal_order,
    capture_paypal_order,
    create_paypal_order_v2,
    create_paypal_subscription,
    recheck_paypal_order,
    sync_paypal_subscription_action,
)
from .pdf_receipt import build_annual_statement_pdf_bytes, build_receipt_pdf_bytes

logger = logging.getLogger(__name__)


def _get_client_ip(request) -> str:
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '')


def _is_admin_user(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and (
            user.is_staff
            or user.is_superuser
            or (hasattr(user, 'profile') and user.profile.is_admin_role)
        )
    )


def _wants_json(request) -> bool:
    accept = request.headers.get('Accept', '')
    return (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in accept
    )


def _extract_tx_error_code(tx, default: str = 'payment_failed') -> str:
    if not tx:
        return default
    raw_resp = getattr(tx, 'raw_response', None)
    if isinstance(raw_resp, dict):
        err_code = str(raw_resp.get('errorCode') or '').strip()
        if err_code:
            mapped_code, _ = friendly_donor_stk_error_with_code(
                error_code=err_code,
                err_msg=getattr(tx, 'result_desc', '') or str(raw_resp.get('errorMessage') or ''),
            )
            return mapped_code
        exc_type = str(raw_resp.get('exception_type') or '').lower()
        if 'timeout' in exc_type:
            return 'timeout'
        if 'connection' in exc_type:
            return 'connection_error'
    if getattr(tx, 'result_code', None) is not None:
        return str(tx.result_code)
    return default


def _payment_json(
    request,
    *,
    ok: bool,
    code: str,
    message: str,
    detail: str = '',
    http_status: int = 200,
    **extra,
) -> JsonResponse:
    include_detail = bool(getattr(settings, 'DEBUG', False)) or _is_admin_user(getattr(request, 'user', None))
    payload = {
        'ok': bool(ok),
        'code': str(code or ''),
        'message': str(message or ''),
        'detail': str(detail or '') if include_detail else '',
        **extra,
    }
    return JsonResponse(payload, status=http_status)


def _paypal_json(
    request,
    *,
    ok: bool,
    code: str,
    message: str,
    detail: str = '',
    http_status: int = 200,
    **extra,
) -> JsonResponse:
    """
    PayPal JSON response helper:
    Technical details are strictly exposed ONLY to authenticated admin/staff users,
    never to public donors (even when DEBUG=True).
    """
    is_admin = _is_admin_user(getattr(request, 'user', None))
    payload = {
        'ok': bool(ok),
        'code': str(code or ''),
        'message': str(message or ''),
        'detail': str(detail or '') if is_admin else '',
        **extra,
    }
    return JsonResponse(payload, status=http_status)


def _parse_json_or_post(request) -> dict:
    """Accept either JSON body or standard form-encoded POST data."""
    content_type = (request.content_type or '').lower()
    if 'application/json' in content_type and request.body:
        try:
            data = json.loads(request.body.decode('utf-8'))
            if isinstance(data, dict):
                return data
        except ValueError:
            return {}
    return request.POST.dict()


def _form_error_code_and_message(form) -> tuple[str, str, str]:
    detail_text = form.errors.as_text()
    if 'mpesa_phone' in form.errors:
        return 'invalid_phone', str(form.errors['mpesa_phone'][0]), detail_text
    if 'amount' in form.errors:
        amt_msg = str(form.errors['amount'][0])
        code = 'amount_too_low' if ('minimum' in amt_msg.lower() or 'whole' in amt_msg.lower() or 'exceed' in amt_msg.lower()) else 'invalid_amount'
        return code, amt_msg, detail_text
    for field, errs in form.errors.items():
        if errs:
            return 'invalid_form', str(errs[0]), detail_text
    return 'invalid_form', 'Please check your donation details and try again.', detail_text


class DonateView(View):
    """Real multi-gateway donation page (M-Pesa Daraja STK Push, PayPal, Bank Wire)."""

    template_name = 'donations/donate.html'

    def _base_context(self, form, request=None):
        config = PaymentIntegrationConfig.get_solo()
        paypal_active = config.is_paypal_active()
        return {
            'form': form,
            'payment_config': config,
            'paypal_active': paypal_active,
            'paypal_client_id': config.get_paypal_client_id() if paypal_active else '',
            'paypal_currency': config.get_paypal_currency(),
            'paypal_env': config.get_paypal_environment(),
            'show_card_coming_soon': bool(config.show_card_coming_soon),
            'active_payment_choices': getattr(form, 'active_payment_choices', []),
            'is_admin_viewer': _is_admin_user(getattr(request, 'user', None)) if request else False,
            'programs': Program.objects.filter(is_active=True).order_by('order'),
            'recent_donations': Donation.objects.filter(status=Donation.STATUS_COMPLETED).order_by('-confirmed_at', '-created_at')[:6],
            'debug_mode': bool(getattr(settings, 'DEBUG', False)),
        }

    def get(self, request):
        config = PaymentIntegrationConfig.get_solo()
        if config.is_mpesa_active():
            initial = {'currency': Donation.KES, 'payment_method': Donation.MPESA, 'amount': 2500}
        elif config.is_paypal_active():
            initial = {
                'currency': config.get_paypal_currency(),
                'payment_method': Donation.PAYPAL,
                'amount': 25,
            }
        elif config.bank_enabled:
            initial = {'currency': Donation.KES, 'payment_method': Donation.BANK, 'amount': 2500}
        else:
            initial = {'currency': Donation.KES, 'amount': 2500}
        if request.user.is_authenticated:
            initial['donor_name'] = request.user.get_full_name() or request.user.username
            if request.user.email:
                initial['donor_email'] = request.user.email
            profile = getattr(request.user, 'profile', None)
            if profile and profile.phone:
                initial['mpesa_phone'] = profile.phone
        form = DonationForm(initial=initial)
        return render(request, self.template_name, self._base_context(form, request=request))

    @method_decorator(ratelimit(key='ip', rate='12/m', method='POST', block=False))
    def post(self, request):
        config = PaymentIntegrationConfig.get_solo()
        form = DonationForm(request.POST)
        wants_json = _wants_json(request)

        if getattr(request, 'limited', False):
            limit_msg = 'Too many payment requests from your network. Please wait a minute before retrying.'
            if wants_json:
                return _payment_json(request, ok=False, code='rate_limited', message=limit_msg, detail='IP rate limit (12/m) exceeded.', http_status=429)
            messages.error(request, limit_msg)
            return render(request, self.template_name, self._base_context(form, request=request), status=429)

        # Hourly IP velocity guard
        client_ip = _get_client_ip(request) or 'unknown'
        velocity_key = f'donation_velocity_{client_ip}'
        hourly_hits = cache.get(velocity_key, 0)
        if hourly_hits >= (config.max_attempts_per_hour_per_ip or 12):
            vel_msg = 'Hourly donation attempt limit reached from your IP for security. Contact our Finance team if you need assistance.'
            if wants_json:
                return _payment_json(request, ok=False, code='rate_limited', message=vel_msg, detail=f'Hourly IP velocity limit hit ({hourly_hits}).', http_status=429)
            messages.error(request, vel_msg)
            return render(request, self.template_name, self._base_context(form, request=request), status=429)

        if not form.is_valid():
            if wants_json:
                err_code, err_msg, err_detail = _form_error_code_and_message(form)
                return _payment_json(request, ok=False, code=err_code, message=err_msg, detail=err_detail, http_status=400)
            return render(request, self.template_name, self._base_context(form, request=request))

        idem_key = (form.cleaned_data.get('idempotency_key') or '').strip()[:80]
        if idem_key:
            existing = Donation.objects.filter(idempotency_key=idem_key).first()
            if existing:
                pending_url = reverse('donations:pending_status', kwargs={'reference': existing.transaction_reference})
                if wants_json:
                    return _payment_json(
                        request,
                        ok=True,
                        code='already_pending',
                        message='Your previous pledge is already open.',
                        redirect_url=pending_url,
                        reference=existing.transaction_reference,
                    )
                return redirect(pending_url)

        # Duplicate submission cooldown check within 60 seconds
        email = form.cleaned_data['donor_email']
        amt = form.cleaned_data['amount']
        method = form.cleaned_data['payment_method']
        dup = Donation.objects.filter(
            donor_email__iexact=email,
            amount=amt,
            payment_method=method,
            status=Donation.STATUS_PENDING,
            created_at__gte=timezone.now() - timedelta(seconds=60),
        ).first()
        if dup:
            pending_url = reverse('donations:pending_status', kwargs={'reference': dup.transaction_reference})
            if wants_json:
                return _payment_json(
                    request,
                    ok=True,
                    code='already_pending',
                    message='Your previous identical pledge is already open below.',
                    redirect_url=pending_url,
                    reference=dup.transaction_reference,
                )
            messages.info(request, 'Your previous identical pledge is already open below.')
            return redirect(pending_url)

        cache.set(velocity_key, hourly_hits + 1, 3600)

        user = request.user if request.user.is_authenticated else None
        donation = form.save(commit=False)
        donation.user = user
        donation.status = Donation.STATUS_PENDING
        donation.idempotency_key = idem_key or None
        donation.save()

        # Monthly recurring gift plan (never auto-billed silently)
        if donation.frequency == Donation.MONTHLY:
            plan = RecurringDonationPlan.objects.create(
                user=user,
                donor_name=donation.donor_name,
                donor_email=donation.donor_email,
                donor_country=donation.donor_country,
                mpesa_phone=donation.mpesa_phone,
                payment_method=donation.payment_method,
                amount=donation.amount,
                currency=donation.currency,
                dedicated_program=donation.dedicated_program,
                next_due_date=timezone.now().date() + timedelta(days=30),
            )
            donation.recurring_plan = plan
            donation.save(update_fields=['recurring_plan'])

        pending_url = reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference})

        if donation.payment_method == Donation.MPESA:
            try:
                _tx, ok, msg = initiate_stk_push(donation, request=request, user=user, idempotency_key=idem_key)
                if wants_json:
                    if ok:
                        return _payment_json(
                            request,
                            ok=True,
                            code='stk_sent',
                            message=msg,
                            detail=getattr(_tx, 'result_desc', ''),
                            redirect_url=pending_url,
                            reference=donation.transaction_reference,
                        )
                    return _payment_json(
                        request,
                        ok=False,
                        code=_extract_tx_error_code(_tx, 'stk_failed'),
                        message=msg,
                        detail=getattr(_tx, 'result_desc', ''),
                        reference=donation.transaction_reference,
                        redirect_url=pending_url,
                        http_status=502,
                    )
            except DarajaError as exc:
                logger.exception('M-Pesa initiation error for %s: %s', donation.transaction_reference, exc)
                tech_detail = f'[{type(exc).__name__}] {exc}'
                mark_stk_initiation_failed(donation, tech_detail, 'M-Pesa STK Configuration Error')
                if wants_json:
                    return _payment_json(
                        request,
                        ok=False,
                        code='config_error',
                        message=FRIENDLY_DONOR_PAYMENT_ERROR,
                        detail=tech_detail,
                        reference=donation.transaction_reference,
                        redirect_url=pending_url,
                        http_status=502,
                    )
            except ValueError as exc:
                donation.status = Donation.STATUS_FAILED
                donation.failure_reason = str(exc)
                donation.save(update_fields=['status', 'failure_reason'])
                if wants_json:
                    return _payment_json(
                        request,
                        ok=False,
                        code='invalid_input',
                        message=str(exc),
                        detail=str(exc),
                        reference=donation.transaction_reference,
                        http_status=400,
                    )
            return redirect(pending_url)

        if donation.payment_method == Donation.PAYPAL:
            try:
                if donation.frequency == Donation.MONTHLY and donation.recurring_plan_id:
                    plan = donation.recurring_plan
                    plan.status = RecurringDonationPlan.STATUS_PAUSED
                    plan.save(update_fields=['status'])
                    sub_data = create_paypal_subscription(plan, donation, request)
                    approve_url = sub_data.get('approve_url', '')
                    if wants_json:
                        return _paypal_json(
                            request,
                            ok=True,
                            code='subscription_created',
                            message='Redirecting to PayPal monthly giving approval...',
                            redirect_url=approve_url,
                            subscription_id=sub_data['subscription_id'],
                            reference=donation.transaction_reference,
                        )
                    return redirect(approve_url or pending_url)
                order_data = create_paypal_order_v2(donation, request)
                approve_url = order_data.get('approve_url', '')
                if wants_json:
                    return _paypal_json(
                        request,
                        ok=True,
                        code='order_created',
                        message='Redirecting to PayPal checkout...',
                        redirect_url=approve_url,
                        order_id=order_data['order_id'],
                        reference=donation.transaction_reference,
                    )
                return redirect(approve_url or pending_url)
            except (PayPalError, GatewayError) as exc:
                logger.error('PayPal initiation failed for %s: %s', donation.transaction_reference, exc)
                donation.status = Donation.STATUS_FAILED
                donation.failure_reason = str(exc)[:500]
                donation.save(update_fields=['status', 'failure_reason'])
                if wants_json:
                    return _paypal_json(
                        request,
                        ok=False,
                        code='paypal_error',
                        message=FRIENDLY_PAYPAL_DONOR_ERROR,
                        detail=str(exc),
                        reference=donation.transaction_reference,
                        http_status=502,
                    )
                messages.error(request, FRIENDLY_PAYPAL_DONOR_ERROR)
                return redirect(pending_url)

        # Direct Bank Wire remains Pending until admin reconciliation
        bank_msg = f'Pledge {donation.transaction_reference} recorded as Pending. Transfer funds using reference {donation.transaction_reference} so our Finance team can verify and issue your official PDF receipt.'
        if wants_json:
            return _payment_json(request, ok=True, code='bank_pending', message=bank_msg, redirect_url=pending_url, reference=donation.transaction_reference)
        messages.info(request, bank_msg)
        return redirect(pending_url)


class PayPalCreateOrderView(View):
    """
    PayPal Orders v2 server-side order creation endpoint called by PayPal JS SDK Smart Buttons.
    Validates donor inputs server-side, stores a Pending Donation, and creates the order on PayPal.
    Never stores card data and never exposes technical API details to non-admin donors.
    """

    @method_decorator(ratelimit(key='ip', rate='12/m', method='POST', block=False))
    def post(self, request):
        config = PaymentIntegrationConfig.get_solo()
        if getattr(request, 'limited', False):
            return _paypal_json(
                request,
                ok=False,
                code='rate_limited',
                message='Too many payment attempts. Please wait a minute and try again.',
                detail='PayPal create order IP rate limit (12/m) exceeded.',
                http_status=429,
            )

        client_ip = _get_client_ip(request) or 'unknown'
        velocity_key = f'donation_velocity_{client_ip}'
        hourly_hits = cache.get(velocity_key, 0)
        if hourly_hits >= (config.max_attempts_per_hour_per_ip or 12):
            return _paypal_json(
                request,
                ok=False,
                code='rate_limited',
                message='Hourly donation attempt limit reached from your network. Please contact our Finance team for help.',
                detail=f'Hourly IP velocity limit reached ({hourly_hits}).',
                http_status=429,
            )

        raw = _parse_json_or_post(request)
        post_data = dict(raw)
        post_data['payment_method'] = Donation.PAYPAL
        if not post_data.get('frequency'):
            post_data['frequency'] = Donation.ONE_TIME
        if not post_data.get('donor_country'):
            post_data['donor_country'] = 'International'

        form = DonationForm(post_data)
        if not form.is_valid():
            err_code, err_msg, err_detail = _form_error_code_and_message(form)
            return _paypal_json(request, ok=False, code=err_code, message=err_msg, detail=err_detail, http_status=400)

        idem_key = (form.cleaned_data.get('idempotency_key') or '').strip()[:80]
        if idem_key:
            existing = Donation.objects.filter(
                idempotency_key=idem_key,
                payment_method=Donation.PAYPAL,
                status=Donation.STATUS_PENDING,
                is_deleted=False,
            ).first()
            if existing and existing.paypal_order_id:
                return _paypal_json(
                    request,
                    ok=True,
                    code='order_created',
                    message='PayPal checkout ready.',
                    order_id=existing.paypal_order_id,
                    reference=existing.transaction_reference,
                    amount=f'{existing.amount:.2f}',
                    currency=existing.currency,
                    pending_url=reverse('donations:pending_status', kwargs={'reference': existing.transaction_reference}),
                )

        cache.set(velocity_key, hourly_hits + 1, 3600)
        user = request.user if request.user.is_authenticated else None
        donation = form.save(commit=False)
        donation.user = user
        donation.payment_method = Donation.PAYPAL
        donation.status = Donation.STATUS_PENDING
        donation.idempotency_key = idem_key or None
        donation.save()

        try:
            order_data = create_paypal_order_v2(donation, request)
        except PayPalError as exc:
            logger.error('PayPalCreateOrderView failed for %s: %s', donation.transaction_reference, exc)
            donation.status = Donation.STATUS_FAILED
            donation.failure_reason = str(exc)[:500]
            donation.save(update_fields=['status', 'failure_reason'])
            return _paypal_json(
                request,
                ok=False,
                code='paypal_create_failed',
                message=FRIENDLY_PAYPAL_DONOR_ERROR,
                detail=str(exc),
                reference=donation.transaction_reference,
                http_status=502,
            )

        return _paypal_json(
            request,
            ok=True,
            code='order_created',
            message='PayPal order created.',
            order_id=order_data['order_id'],
            approve_url=order_data.get('approve_url', ''),
            reference=donation.transaction_reference,
            amount=order_data['amount'],
            currency=order_data['currency'],
            pending_url=reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference}),
        )


class PayPalCaptureOrderView(View):
    """
    PayPal Orders v2 server-side capture endpoint called after PayPal JS button approval.
    NEVER trusts browser-sent status, amount, or currency.
    Marks Donation as Paid ONLY when PayPal capture API returns COMPLETED and exact amount/currency match.
    """

    @method_decorator(ratelimit(key='ip', rate='20/m', method='POST', block=False))
    def post(self, request):
        if getattr(request, 'limited', False):
            return _paypal_json(
                request,
                ok=False,
                code='rate_limited',
                message='Too many capture requests. Please wait a moment.',
                detail='PayPal capture rate limit (20/m) exceeded.',
                http_status=429,
            )

        raw = _parse_json_or_post(request)
        order_id = str(raw.get('order_id') or raw.get('orderID') or '').strip()
        reference = str(raw.get('reference') or '').strip()

        ok, code, msg, detail, donation = capture_paypal_order(order_id, reference=reference, request=request)
        extra = {}
        if donation is not None:
            extra['reference'] = donation.transaction_reference
            extra['status'] = donation.status
            extra['pending_url'] = reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference})
            if donation.status == Donation.STATUS_COMPLETED:
                extra['receipt_url'] = reverse('donations:receipt', kwargs={'reference': donation.transaction_reference})
                extra['receipt_pdf_url'] = reverse('donations:receipt_pdf', kwargs={'reference': donation.transaction_reference})
                extra['receipt_number'] = donation.receipt_number or ''
                extra['paypal_capture_id'] = donation.paypal_capture_id or ''

        http_status = 200 if ok else (
            400 if code in ('invalid_order', 'not_found', 'mismatch', 'denied', 'instrument_declined', 'amount_mismatch')
            else (202 if code == 'pending' else 502)
        )
        return _paypal_json(
            request,
            ok=ok,
            code=code,
            message=msg,
            detail=detail,
            http_status=http_status,
            **extra,
        )


class PayPalCancelOrderView(View):
    """Records clean donor-initiated PayPal checkout cancellation from JS onCancel."""

    @method_decorator(ratelimit(key='ip', rate='20/m', method='POST', block=False))
    def post(self, request):
        raw = _parse_json_or_post(request)
        order_id = str(raw.get('order_id') or raw.get('orderID') or '').strip()
        reference = str(raw.get('reference') or '').strip()
        ok, msg, donation = cancel_paypal_order(order_id=order_id, reference=reference, request=request)
        return _paypal_json(
            request,
            ok=ok,
            code='cancelled',
            message=msg,
            reference=donation.transaction_reference if donation else reference,
            status=donation.status if donation else '',
        )


class PayPalCreateSubscriptionView(View):
    """Creates a monthly PayPal Subscriptions v1 subscription server-side for PayPal Smart Buttons."""

    @method_decorator(ratelimit(key='ip', rate='12/m', method='POST', block=False))
    def post(self, request):
        config = PaymentIntegrationConfig.get_solo()
        if getattr(request, 'limited', False):
            return _paypal_json(
                request,
                ok=False,
                code='rate_limited',
                message='Too many requests. Please wait a minute and try again.',
                detail='PayPal subscription create rate limit exceeded.',
                http_status=429,
            )

        client_ip = _get_client_ip(request) or 'unknown'
        velocity_key = f'donation_velocity_{client_ip}'
        hourly_hits = cache.get(velocity_key, 0)
        if hourly_hits >= (config.max_attempts_per_hour_per_ip or 12):
            return _paypal_json(
                request,
                ok=False,
                code='rate_limited',
                message='Hourly donation attempt limit reached from your network.',
                detail=f'Hourly velocity limit hit ({hourly_hits}).',
                http_status=429,
            )

        raw = _parse_json_or_post(request)
        post_data = dict(raw)
        post_data['payment_method'] = Donation.PAYPAL
        post_data['frequency'] = Donation.MONTHLY
        if not post_data.get('donor_country'):
            post_data['donor_country'] = 'International'

        form = DonationForm(post_data)
        if not form.is_valid():
            err_code, err_msg, err_detail = _form_error_code_and_message(form)
            return _paypal_json(request, ok=False, code=err_code, message=err_msg, detail=err_detail, http_status=400)

        cache.set(velocity_key, hourly_hits + 1, 3600)
        user = request.user if request.user.is_authenticated else None
        donation = form.save(commit=False)
        donation.user = user
        donation.payment_method = Donation.PAYPAL
        donation.frequency = Donation.MONTHLY
        donation.status = Donation.STATUS_PENDING
        donation.save()

        plan = RecurringDonationPlan.objects.create(
            user=user,
            donor_name=donation.donor_name,
            donor_email=donation.donor_email,
            donor_country=donation.donor_country,
            payment_method=Donation.PAYPAL,
            amount=donation.amount,
            currency=donation.currency,
            dedicated_program=donation.dedicated_program,
            status=RecurringDonationPlan.STATUS_PAUSED,
            next_due_date=timezone.now().date() + timedelta(days=30),
        )
        donation.recurring_plan = plan
        donation.save(update_fields=['recurring_plan'])

        try:
            sub_data = create_paypal_subscription(plan, donation, request)
        except PayPalError as exc:
            logger.error('PayPalCreateSubscriptionView failed for %s: %s', donation.transaction_reference, exc)
            donation.status = Donation.STATUS_FAILED
            donation.failure_reason = str(exc)[:500]
            donation.save(update_fields=['status', 'failure_reason'])
            plan.status = RecurringDonationPlan.STATUS_CANCELLED
            plan.save(update_fields=['status'])
            return _paypal_json(
                request,
                ok=False,
                code='paypal_subscription_failed',
                message=FRIENDLY_PAYPAL_DONOR_ERROR,
                detail=str(exc),
                reference=donation.transaction_reference,
                http_status=502,
            )

        return _paypal_json(
            request,
            ok=True,
            code='subscription_created',
            message='PayPal monthly subscription created.',
            subscription_id=sub_data['subscription_id'],
            plan_id=sub_data['plan_id'],
            approve_url=sub_data.get('approve_url', ''),
            reference=donation.transaction_reference,
            amount=sub_data['amount'],
            currency=sub_data['currency'],
            pending_url=reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference}),
        )


class PayPalActivateSubscriptionView(View):
    """Server-side verification of an approved PayPal monthly subscription."""

    @method_decorator(ratelimit(key='ip', rate='20/m', method='POST', block=False))
    def post(self, request):
        raw = _parse_json_or_post(request)
        sub_id = str(raw.get('subscription_id') or raw.get('subscriptionID') or '').strip()
        ok, code, msg, detail, donation = activate_paypal_subscription(sub_id, request=request)
        extra = {}
        if donation is not None:
            extra['reference'] = donation.transaction_reference
            extra['status'] = donation.status
            extra['pending_url'] = reverse('donations:pending_status', kwargs={'reference': donation.transaction_reference})
            if donation.status == Donation.STATUS_COMPLETED:
                extra['receipt_url'] = reverse('donations:receipt', kwargs={'reference': donation.transaction_reference})
                extra['receipt_pdf_url'] = reverse('donations:receipt_pdf', kwargs={'reference': donation.transaction_reference})
                extra['receipt_number'] = donation.receipt_number or ''
        return _paypal_json(
            request,
            ok=ok,
            code=code,
            message=msg,
            detail=detail,
            http_status=200 if ok else 400,
            **extra,
        )


class PendingStatusView(View):
    """Live 3-second polling status & retry screen for Pending/Failed/Completed donations."""

    template_name = 'donations/pending_stk.html'

    def get(self, request, reference):
        donation = get_object_or_404(Donation, transaction_reference=reference)
        paypal_notice = ''

        if donation.payment_method == Donation.PAYPAL and donation.status == Donation.STATUS_PENDING:
            if request.GET.get('cancelled') == '1':
                _ok, msg, _d = cancel_paypal_order(
                    order_id=request.GET.get('token', ''),
                    reference=donation.transaction_reference,
                    request=request,
                )
                donation.refresh_from_db()
                paypal_notice = msg
            elif request.GET.get('subscription_id'):
                _ok, _code, msg, _detail, _d = activate_paypal_subscription(
                    request.GET.get('subscription_id', ''),
                    donation=donation,
                    request=request,
                )
                donation.refresh_from_db()
                paypal_notice = msg
            elif request.GET.get('token'):
                ok, _code, msg, _detail, _d = capture_paypal_order(
                    request.GET.get('token', ''),
                    reference=donation.transaction_reference,
                    request=request,
                )
                donation.refresh_from_db()
                paypal_notice = msg
                if ok and donation.status == Donation.STATUS_COMPLETED:
                    return redirect('donations:receipt', reference=donation.transaction_reference)

        latest_tx = donation.mpesa_transactions.order_by('-created_at').first()
        is_admin_viewer = _is_admin_user(request.user)
        donor_failure_text = donation.failure_reason
        if donation.payment_method == Donation.PAYPAL and donation.status == Donation.STATUS_FAILED and not is_admin_viewer:
            if 'cancel' in (donation.failure_reason or '').lower():
                donor_failure_text = 'PayPal checkout was cancelled before payment was captured. No funds were charged.'
            elif 'mismatch' in (donation.failure_reason or '').lower():
                donor_failure_text = 'Payment verification failed because the amount or currency did not match your pledge. Our Finance team has been notified.'
            else:
                donor_failure_text = FRIENDLY_PAYPAL_DONOR_ERROR

        return render(request, self.template_name, {
            'donation': donation,
            'latest_tx': latest_tx,
            'payment_config': PaymentIntegrationConfig.get_solo(),
            'cancelled': request.GET.get('cancelled') == '1',
            'paypal_notice': paypal_notice,
            'donor_failure_text': donor_failure_text,
            'is_admin_viewer': is_admin_viewer,
        })


class PollDonationStatusView(View):
    """AJAX polling endpoint returning live database status and optional throttled Daraja/PayPal status check."""

    @method_decorator(ratelimit(key='ip', rate='40/m', method='GET', block=False))
    def get(self, request, reference):
        if getattr(request, 'limited', False):
            return _payment_json(request, ok=False, code='rate_limited', message='Too many status checks. Please wait a moment.', detail='Poll rate limit (40/m) reached.', http_status=429)

        donation = get_object_or_404(Donation, transaction_reference=reference)
        paypal_detail = ''
        if donation.status == Donation.STATUS_PENDING and donation.payment_method == Donation.MPESA:
            latest_pending = donation.mpesa_transactions.filter(
                status=MpesaTransaction.STATUS_PENDING,
                checkout_request_id__gt='',
            ).order_by('-created_at').first()
            if latest_pending:
                pending_over_60s = timezone.now() - latest_pending.created_at >= timedelta(seconds=60)
                if request.GET.get('query') == '1' or pending_over_60s:
                    cooldown_ok = not latest_pending.last_queried_at or (
                        timezone.now() - latest_pending.last_queried_at >= timedelta(seconds=15)
                    )
                    if cooldown_ok:
                        try:
                            query_stk_status(latest_pending, request=request)
                            donation.refresh_from_db()
                        except DarajaError as exc:
                            logger.info('Throttled poll Daraja query note for %s: %s', reference, exc)

        elif (
            donation.status == Donation.STATUS_PENDING
            and donation.payment_method == Donation.PAYPAL
            and (donation.paypal_order_id or donation.gateway_session_id)
        ):
            pending_over_30s = timezone.now() - donation.created_at >= timedelta(seconds=30)
            if request.GET.get('query') == '1' or pending_over_30s:
                pp_cooldown_key = f'bohn:pp_poll:{donation.transaction_reference}'
                if not cache.get(pp_cooldown_key):
                    cache.set(pp_cooldown_key, '1', 15)
                    try:
                        _st, paypal_detail = recheck_paypal_order(donation, request=request)
                        donation.refresh_from_db()
                    except Exception as exc:
                        logger.info('Throttled PayPal recheck note for %s: %s', reference, exc)

        last_tx = donation.mpesa_transactions.order_by('-created_at').first()
        is_failed = donation.status == Donation.STATUS_FAILED
        is_refunded = donation.status == Donation.STATUS_REFUNDED
        if donation.status == Donation.STATUS_COMPLETED:
            poll_code = 'paid'
            poll_msg = 'Payment confirmed.'
        elif is_refunded:
            poll_code = 'refunded'
            poll_msg = 'This donation was refunded via PayPal.'
        elif is_failed:
            if donation.payment_method == Donation.PAYPAL:
                poll_code = 'cancelled' if 'cancel' in (donation.failure_reason or '').lower() else 'paypal_failed'
                poll_msg = (
                    'PayPal checkout was cancelled before payment was captured.'
                    if poll_code == 'cancelled'
                    else FRIENDLY_PAYPAL_DONOR_ERROR
                )
            else:
                poll_code = _extract_tx_error_code(last_tx, 'payment_failed')
                poll_msg = donation.failure_reason or FRIENDLY_DONOR_PAYMENT_ERROR
        else:
            poll_code = 'pending'
            poll_msg = (
                'Waiting for PayPal confirmation...'
                if donation.payment_method == Donation.PAYPAL
                else 'Waiting for your phone...'
            )

        helper = _paypal_json if donation.payment_method == Donation.PAYPAL else _payment_json
        raw_detail = paypal_detail or (donation.failure_reason if donation.payment_method == Donation.PAYPAL else (last_tx.result_desc if last_tx else ''))
        public_failure = poll_msg if (donation.payment_method == Donation.PAYPAL and not _is_admin_user(request.user)) else donation.failure_reason
        return helper(
            request,
            ok=not is_failed,
            code=poll_code,
            message=poll_msg,
            detail=raw_detail,
            reference=donation.transaction_reference,
            status_code_text=donation.status,
            status_display=donation.get_status_display(),
            failure_reason=public_failure,
            receipt_number=donation.receipt_number or '',
            mpesa_receipt_number=donation.mpesa_receipt_number or '',
            paypal_capture_id=donation.paypal_capture_id or '',
            receipt_url=reverse('donations:receipt', kwargs={'reference': donation.transaction_reference}),
            **{'status': donation.status},
        )


class RetryMpesaStkView(View):
    """Triggers a fresh Daraja STK Push prompt on an incomplete M-Pesa donation."""

    @method_decorator(ratelimit(key='ip', rate='6/m', method='POST', block=False))
    def post(self, request, reference):
        wants_json = _wants_json(request)
        pending_url = reverse('donations:pending_status', kwargs={'reference': reference})

        if getattr(request, 'limited', False):
            limit_msg = 'Too many retry attempts. Please wait a minute before trying again.'
            if wants_json:
                return _payment_json(request, ok=False, code='rate_limited', message=limit_msg, detail='Retry rate limit (6/m) reached.', http_status=429)
            messages.error(request, limit_msg)
            return redirect(pending_url)

        donation = get_object_or_404(Donation, transaction_reference=reference, payment_method=Donation.MPESA)
        if donation.status == Donation.STATUS_COMPLETED:
            receipt_url = reverse('donations:receipt', kwargs={'reference': donation.transaction_reference})
            if wants_json:
                return _payment_json(request, ok=True, code='paid', message='Payment is already confirmed.', redirect_url=receipt_url, reference=donation.transaction_reference)
            return redirect(receipt_url)

        new_phone = request.POST.get('mpesa_phone', '').strip()
        if new_phone:
            try:
                donation.mpesa_phone = normalize_kenyan_phone(new_phone)
            except ValueError as exc:
                if wants_json:
                    return _payment_json(request, ok=False, code='invalid_phone', message=str(exc), detail=str(exc), http_status=400)
                messages.error(request, str(exc))
                return redirect(pending_url)

        # Re-open donation as pending before issuing fresh STK push
        donation.status = Donation.STATUS_PENDING
        donation.failure_reason = ''
        donation.save(update_fields=['mpesa_phone', 'status', 'failure_reason'])

        try:
            user = request.user if request.user.is_authenticated else None
            _tx, ok, msg = initiate_stk_push(donation, request=request, user=user)
            if wants_json:
                if ok:
                    return _payment_json(
                        request,
                        ok=True,
                        code='stk_sent',
                        message=msg,
                        detail=getattr(_tx, 'result_desc', ''),
                        reference=donation.transaction_reference,
                        mpesa_phone=donation.mpesa_phone,
                    )
                return _payment_json(
                    request,
                    ok=False,
                    code=_extract_tx_error_code(_tx, 'stk_failed'),
                    message=msg,
                    detail=getattr(_tx, 'result_desc', ''),
                    reference=donation.transaction_reference,
                    http_status=502,
                )
        except DarajaError as exc:
            logger.exception('M-Pesa retry error for %s: %s', donation.transaction_reference, exc)
            tech_detail = f'[{type(exc).__name__}] {exc}'
            mark_stk_initiation_failed(donation, tech_detail, 'M-Pesa STK Retry Error')
            if wants_json:
                return _payment_json(
                    request,
                    ok=False,
                    code='config_error',
                    message=FRIENDLY_DONOR_PAYMENT_ERROR,
                    detail=tech_detail,
                    reference=donation.transaction_reference,
                    http_status=502,
                )
        except ValueError as exc:
            donation.status = Donation.STATUS_FAILED
            donation.failure_reason = str(exc)
            donation.save(update_fields=['status', 'failure_reason'])
            if wants_json:
                return _payment_json(request, ok=False, code='invalid_input', message=str(exc), detail=str(exc), http_status=400)

        return redirect(pending_url)


class DonationReceiptView(DetailView):
    """Printable receipt / statement displaying real cleared status and DB org details."""

    model = Donation
    template_name = 'donations/receipt.html'
    context_object_name = 'donation'
    slug_field = 'transaction_reference'
    slug_url_kwarg = 'reference'

    def get_object(self, queryset=None):
        obj = super().get_object(queryset=queryset)
        if obj.user_id is not None:
            if not self.request.user.is_authenticated:
                raise PermissionDenied("Sign in as the donor to view this receipt.")
            if obj.user_id != self.request.user.id and not _is_admin_user(self.request.user):
                raise PermissionDenied("You are not authorized to view another user's donation receipt.")
        return obj

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['payment_config'] = PaymentIntegrationConfig.get_solo()
        return ctx


class DonationReceiptPDFView(View):
    """Downloadable official ReportLab PDF receipt (or Unconfirmed Statement if not paid)."""

    def get(self, request, reference):
        donation = get_object_or_404(Donation, transaction_reference=reference, is_deleted=False)
        if donation.user_id is not None:
            if not request.user.is_authenticated:
                raise PermissionDenied("Sign in as the donor to download this receipt.")
            if donation.user_id != request.user.id and not _is_admin_user(request.user):
                raise PermissionDenied("You are not authorized to download another user's donation receipt.")
        verify_url = request.build_absolute_uri(donation.get_receipt_url())
        pdf_bytes = build_receipt_pdf_bytes(donation, verification_url=verify_url)
        filename = f'{donation.receipt_number or donation.transaction_reference}.pdf'
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


@method_decorator(csrf_exempt, name='dispatch')
class MpesaCallbackView(View):
    """
    CSRF-exempt Safaricom Daraja STK Push callback receiver.
    Secured via cryptographic URL token and optional IP allowlist + payload logging.
    Never marks Paid unless ResultCode == 0 and amount matches.
    """

    def post(self, request, token):
        config = PaymentIntegrationConfig.get_solo()
        expected_token = config.get_or_create_callback_token()
        source_ip = _get_client_ip(request)

        token_valid = bool(token and expected_token and secrets.compare_digest(token, expected_token))
        allowed_ips = config.get_allowed_callback_ips()
        ip_valid = (not allowed_ips) or (source_ip in allowed_ips)

        try:
            payload = json.loads(request.body.decode('utf-8')) if request.body else {}
        except ValueError:
            payload = {'invalid_json': True}
        if not isinstance(payload, dict):
            payload = {'invalid_json': True, 'raw_value': str(payload)[:300]}

        authorized = token_valid and ip_valid
        ok, msg = process_stk_callback(payload, source_ip=source_ip, token_valid=authorized, request=request)

        if not authorized:
            return JsonResponse({'ResultCode': 1, 'ResultDesc': 'Unauthorized callback'}, status=403)
        if payload.get('invalid_json'):
            return JsonResponse({'ResultCode': 1, 'ResultDesc': 'Invalid JSON payload'}, status=400)
        return JsonResponse({'ResultCode': 0, 'ResultDesc': 'Accepted'}, status=200)


@method_decorator(csrf_exempt, name='dispatch')
class PayPalWebhookView(View):
    """Verified PayPal Orders v2 webhook handler."""

    def post(self, request):
        try:
            payload = json.loads(request.body.decode('utf-8')) if request.body else {}
        except ValueError:
            return JsonResponse({'error': 'Invalid JSON'}, status=400)

        headers = {
            'PAYPAL-AUTH-ALGO': request.META.get('HTTP_PAYPAL_AUTH_ALGO', ''),
            'PAYPAL-CERT-URL': request.META.get('HTTP_PAYPAL_CERT_URL', ''),
            'PAYPAL-TRANSMISSION-ID': request.META.get('HTTP_PAYPAL_TRANSMISSION_ID', ''),
            'PAYPAL-TRANSMISSION-SIG': request.META.get('HTTP_PAYPAL_TRANSMISSION_SIG', ''),
            'PAYPAL-TRANSMISSION-TIME': request.META.get('HTTP_PAYPAL_TRANSMISSION_TIME', ''),
        }
        ok, msg = process_paypal_webhook(payload, headers, source_ip=_get_client_ip(request), request=request)
        if ok:
            status_code = 200
        elif 'signature' in (msg or '').lower():
            status_code = 403
        else:
            status_code = 400
        return JsonResponse({'received': ok, 'detail': msg}, status=status_code)


class RecurringManageView(View):
    """Donor self-service management for recurring M-Pesa/gateway monthly plans."""

    template_name = 'donations/recurring_manage.html'

    def get(self, request, token):
        plan = get_object_or_404(RecurringDonationPlan, management_token=token)
        return render(request, self.template_name, {
            'plan': plan,
            'history': plan.donations.order_by('-created_at'),
        })

    def post(self, request, token):
        plan = get_object_or_404(RecurringDonationPlan, management_token=token)
        action = request.POST.get('action')

        if action == 'pause':
            if plan.paypal_subscription_id:
                sync_ok, sync_msg = sync_paypal_subscription_action(plan, 'pause')
                if not sync_ok:
                    messages.warning(request, f'Plan paused locally; PayPal sync note: {sync_msg}')
            plan.status = RecurringDonationPlan.STATUS_PAUSED
            plan.save(update_fields=['status'])
            messages.info(request, 'Monthly giving plan has been paused.')
        elif action == 'resume':
            if plan.paypal_subscription_id:
                sync_ok, sync_msg = sync_paypal_subscription_action(plan, 'resume')
                if not sync_ok:
                    messages.warning(request, f'Plan resumed locally; PayPal sync note: {sync_msg}')
            plan.status = RecurringDonationPlan.STATUS_ACTIVE
            plan.save(update_fields=['status'])
            messages.success(request, 'Monthly giving plan resumed.')
        elif action == 'cancel':
            if plan.paypal_subscription_id:
                sync_ok, sync_msg = sync_paypal_subscription_action(plan, 'cancel')
                if not sync_ok:
                    messages.warning(request, f'Plan cancelled locally; PayPal sync note: {sync_msg}')
            plan.status = RecurringDonationPlan.STATUS_CANCELLED
            plan.save(update_fields=['status'])
            messages.info(request, 'Monthly giving plan cancelled.')
        elif action == 'pay_now' and plan.status == RecurringDonationPlan.STATUS_ACTIVE:
            phone_input = request.POST.get('mpesa_phone', '').strip() or plan.mpesa_phone
            try:
                norm_phone = normalize_kenyan_phone(phone_input)
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect('donations:recurring_manage', token=token)

            donation = Donation.objects.create(
                user=plan.user or (request.user if request.user.is_authenticated else None),
                donor_name=plan.donor_name,
                donor_email=plan.donor_email,
                donor_country=plan.donor_country,
                amount=plan.amount,
                currency=plan.currency,
                frequency=Donation.MONTHLY,
                payment_method=Donation.MPESA,
                mpesa_phone=norm_phone,
                status=Donation.STATUS_PENDING,
                dedicated_program=plan.dedicated_program,
                recurring_plan=plan,
            )
            try:
                _tx, ok, msg = initiate_stk_push(donation, request=request)
                if ok:
                    messages.success(request, msg)
            except DarajaError as exc:
                logger.exception('Recurring M-Pesa initiation error for %s: %s', donation.transaction_reference, exc)
                mark_stk_initiation_failed(donation, f'[{type(exc).__name__}] {exc}', 'M-Pesa Recurring Payment Error')
            except ValueError as exc:
                donation.status = Donation.STATUS_FAILED
                donation.failure_reason = str(exc)
                donation.save(update_fields=['status', 'failure_reason'])
            return redirect('donations:pending_status', reference=donation.transaction_reference)

        return redirect('donations:recurring_manage', token=token)


class FinancialTransparencyView(ListView):
    """Public transparency repository with downloadable audited reports and budgets."""

    model = TransparencyDocument
    template_name = 'donations/transparency.html'
    context_object_name = 'documents'

    def get_queryset(self):
        return TransparencyDocument.objects.filter(is_active=True).order_by('-published_date', 'title')

    def get_context_data(self, **kwargs):
        from core.models import TypedOption
        from core.taxonomy import (
            LEGACY_SCOPE_MAPS,
            build_iexact_filter_q,
            resolve_filter_values,
        )
        context = super().get_context_data(**kwargs)
        all_docs = list(self.get_queryset())
        all_docs_qs = self.get_queryset()

        def _filter_bucket(codes):
            cands = []
            for code in codes:
                cands.extend(resolve_filter_values(TypedOption.SCOPE_DOCUMENT_CATEGORY, code))
            return all_docs_qs.filter(build_iexact_filter_q('doc_type', cands)) if cands else all_docs_qs.none()

        context['annual_reports'] = _filter_bucket([TransparencyDocument.ANNUAL_REPORT])
        context['audited_statements'] = _filter_bucket([TransparencyDocument.AUDITED])
        context['budgets'] = _filter_bucket([TransparencyDocument.BUDGET])
        context['policies'] = _filter_bucket([TransparencyDocument.SAFEGUARDING, TransparencyDocument.REGISTRATION])

        # Dynamic ordered grouping across ALL active document categories (including renamed & custom ones)
        legacy_map = LEGACY_SCOPE_MAPS.get(TypedOption.SCOPE_DOCUMENT_CATEGORY, {})
        opts = list(TypedOption.objects.filter(scope=TypedOption.SCOPE_DOCUMENT_CATEGORY))
        opts_by_lower = {o.name.strip().lower(): o for o in opts}
        opts_by_legacy = {o.legacy_code.strip().lower(): o for o in opts if o.legacy_code}

        grouped_map = {}
        grouped_order = {}
        for doc in all_docs:
            raw_type = (doc.doc_type or '').strip()
            low = raw_type.lower()
            opt = opts_by_lower.get(low) or opts_by_legacy.get(low)
            if opt is None and low in legacy_map:
                opt = opts_by_lower.get(legacy_map[low].lower())
            if opt is not None:
                if not opt.is_active or opt.is_deleted:
                    continue
                label = opt.name
                sort_key = (opt.display_order, opt.name.lower())
            else:
                label = legacy_map.get(low, raw_type) or 'Other Documents'
                sort_key = (999999, label.lower())
            grouped_map.setdefault(label, []).append(doc)
            grouped_order[label] = sort_key

        context['grouped_documents'] = [
            {'category': label, 'docs': grouped_map[label]}
            for label in sorted(grouped_map.keys(), key=lambda lbl: grouped_order[lbl])
        ]
        return context


class TransparencyDownloadView(View):
    """Track downloads and serve transparency files."""

    def get(self, request, doc_id):
        doc = get_object_or_404(TransparencyDocument, pk=doc_id, is_active=True)
        doc.downloads_count += 1
        doc.save(update_fields=['downloads_count'])
        if doc.file:
            return redirect(doc.file.url)
        return redirect('donations:transparency')


# ==========================================
# ADMIN DASHBOARD VIEWS
# ==========================================

def _filtered_donations_queryset(request):
    qs = Donation.objects.select_related('dedicated_program', 'reconciled_by').prefetch_related('mpesa_transactions').filter(is_deleted=False)

    q = request.GET.get('q', '').strip()
    if q:
        qs = qs.filter(
            Q(transaction_reference__icontains=q)
            | Q(receipt_number__icontains=q)
            | Q(mpesa_receipt_number__icontains=q)
            | Q(paypal_order_id__icontains=q)
            | Q(paypal_capture_id__icontains=q)
            | Q(donor_name__icontains=q)
            | Q(donor_email__icontains=q)
            | Q(mpesa_phone__icontains=q)
        )

    status = request.GET.get('status', 'all')
    if status != 'all' and status in dict(Donation.STATUS_CHOICES):
        qs = qs.filter(status=status)

    curr = request.GET.get('currency')
    if curr and curr in dict(Donation.CURRENCY_CHOICES):
        qs = qs.filter(currency=curr)

    method = request.GET.get('method')
    if method and method in dict(Donation.PAYMENT_METHOD_CHOICES):
        qs = qs.filter(payment_method=method)

    program_id = request.GET.get('program')
    if program_id and program_id.isdigit():
        qs = qs.filter(dedicated_program_id=int(program_id))

    date_from = request.GET.get('date_from', '').strip()
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)

    date_to = request.GET.get('date_to', '').strip()
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)

    return qs.order_by('-created_at')


def _purge_auto_expired_payment_errors(request=None) -> int:
    """
    If auto_delete_payment_errors_days > 0 on PaymentIntegrationConfig, automatically purge
    failed/cancelled/expired MpesaTransaction error rows older than N days (never touching
    paid/pending transactions or any Donation records) and log a protected AuditLog entry.
    """
    config = PaymentIntegrationConfig.get_solo()
    days = int(getattr(config, 'auto_delete_payment_errors_days', 0) or 0)
    if days <= 0:
        return 0
    cutoff = timezone.now() - timedelta(days=days)
    stale_qs = MpesaTransaction.deletable_errors_queryset().filter(created_at__lt=cutoff).select_related('donation')
    stale_items = list(stale_qs[:500])
    if not stale_items:
        return 0
    refs = [tx.donation.transaction_reference if tx.donation_id else tx.account_reference for tx in stale_items]
    ids = [tx.id for tx in stale_items]
    deleted_count = len(ids)
    MpesaTransaction.deletable_errors_queryset().filter(id__in=ids).delete()
    AuditLog.log(
        'PAYMENT_ERRORS_AUTO_PURGED',
        actor=getattr(request, 'user', None) if request and getattr(request, 'user', None) and request.user.is_authenticated else None,
        target_model='MpesaTransaction',
        target_id=f'count:{deleted_count}',
        details=f'Auto-deleted {deleted_count} payment error record(s) older than {days} day(s): {", ".join(refs[:15])}',
        old_values={'deleted_count': deleted_count, 'older_than_days': days, 'references': refs[:50]},
        request=request,
        is_protected=True,
    )
    return deleted_count


def _filtered_payment_errors_queryset(request):
    qs = (
        MpesaTransaction.objects.filter(
            status__in=[
                MpesaTransaction.STATUS_FAILED,
                MpesaTransaction.STATUS_CANCELLED,
                MpesaTransaction.STATUS_EXPIRED,
            ]
        )
        .select_related('donation')
        .order_by('-created_at')
    )
    status_f = request.GET.get('error_status', '').strip() or request.GET.get('status', '').strip()
    if status_f in (
        MpesaTransaction.STATUS_FAILED,
        MpesaTransaction.STATUS_CANCELLED,
        MpesaTransaction.STATUS_EXPIRED,
    ):
        qs = qs.filter(status=status_f)

    reason_q = (request.GET.get('reason', '') or request.GET.get('error_q', '') or request.GET.get('q', '')).strip()
    if reason_q:
        qs = qs.filter(
            Q(result_desc__icontains=reason_q)
            | Q(donation__failure_reason__icontains=reason_q)
            | Q(donation__transaction_reference__icontains=reason_q)
            | Q(account_reference__icontains=reason_q)
        )

    date_from = (request.GET.get('error_date_from', '') or request.GET.get('date_from', '')).strip()
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)

    date_to = (request.GET.get('error_date_to', '') or request.GET.get('date_to', '')).strip()
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)

    return qs


def _serialize_payment_error_tx(tx) -> dict:
    return {
        'id': tx.id,
        'time': tx.created_at,
        'masked_phone': mask_phone_number(tx.phone_number),
        'amount': tx.amount_kes,
        'currency': tx.donation.currency if tx.donation_id else 'KES',
        'reference': tx.donation.transaction_reference if tx.donation_id else tx.account_reference,
        'status': tx.status,
        'reason': tx.result_desc or (tx.donation.failure_reason if tx.donation_id else '') or 'Unknown Daraja error',
        'is_deletable': tx.is_deletable_error,
    }


@admin_required
def dashboard_donations_view(request):
    """Financial ledger, M-Pesa transaction inspector, reconciliation & transparency documents."""
    _purge_auto_expired_payment_errors(request)
    payment_config = PaymentIntegrationConfig.get_solo()
    doc_form = TransparencyDocumentForm()
    if request.method == 'POST' and request.POST.get('action') == 'upload_doc':
        doc_form = TransparencyDocumentForm(request.POST, request.FILES)
        direct_doc_key = None
        if not request.FILES.get('file') and (request.POST.get('direct_s3_key__file') or '').strip():
            from django.core.exceptions import ValidationError
            from core.storage_utils import consume_direct_upload_for_field
            try:
                direct_doc_key = consume_direct_upload_for_field(request, 'file', allowed_prefixes=('transparency/',))
                if direct_doc_key:
                    doc_form.fields['file'].required = False
            except ValidationError as exc:
                doc_form.add_error('file', ' '.join(exc.messages))
        if doc_form.is_valid():
            doc = doc_form.save(commit=False)
            if direct_doc_key and not doc.file:
                doc.file.name = direct_doc_key
            doc.save()
            AuditLog.log('TRANSPARENCY_DOC_UPLOADED', actor=request.user, target_model='TransparencyDocument', target_id=doc.id, details=doc.title, request=request)
            messages.success(request, f'Document "{doc.title}" ({doc.fiscal_year}) uploaded successfully.')
            return redirect('dashboard:donations')
        messages.error(request, 'Please check errors in the transparency document form.')

    qs = _filtered_donations_queryset(request)

    all_donations = Donation.objects.filter(is_deleted=False)
    completed_donations = all_donations.filter(status=Donation.STATUS_COMPLETED)

    kes_sum = completed_donations.filter(currency=Donation.KES).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    usd_sum = completed_donations.filter(currency=Donation.USD).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    eur_sum = completed_donations.filter(currency=Donation.EUR).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    gbp_sum = completed_donations.filter(currency=Donation.GBP).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')

    mpesa_count = completed_donations.filter(payment_method=Donation.MPESA).count()
    pending_count = all_donations.filter(status=Donation.STATUS_PENDING).count()
    failed_count = all_donations.filter(status=Donation.STATUS_FAILED).count()
    total_donors = completed_donations.values('donor_email').distinct().count()

    paginator = Paginator(qs, 20)
    page_obj = paginator.get_page(request.GET.get('page'))

    documents = TransparencyDocument.objects.all().order_by('-published_date')

    error_base_qs = MpesaTransaction.objects.filter(
        status__in=[
            MpesaTransaction.STATUS_FAILED,
            MpesaTransaction.STATUS_CANCELLED,
            MpesaTransaction.STATUS_EXPIRED,
        ]
    ).select_related('donation').order_by('-created_at')
    total_payment_errors_count = error_base_qs.count()
    recent_error_txs = error_base_qs[:20]
    last_payment_errors = [_serialize_payment_error_tx(tx) for tx in recent_error_txs]

    from core.models import TypedOption
    from core.taxonomy import get_suggestions_for_scope
    return render(request, 'dashboard/donations.html', {
        'page_obj': page_obj,
        'documents': documents,
        'doc_category_suggestions': get_suggestions_for_scope(TypedOption.SCOPE_DOCUMENT_CATEGORY),
        'last_payment_errors': last_payment_errors,
        'total_payment_errors_count': total_payment_errors_count,
        'auto_delete_payment_errors_days': payment_config.auto_delete_payment_errors_days,
        'doc_form': doc_form,
        'programs': Program.objects.order_by('title'),
        'kes_sum': kes_sum,
        'usd_sum': usd_sum,
        'eur_sum': eur_sum,
        'gbp_sum': gbp_sum,
        'mpesa_count': mpesa_count,
        'pending_count': pending_count,
        'failed_count': failed_count,
        'total_donors': total_donors,
        'total_count': all_donations.count(),
        'status_filter': request.GET.get('status', 'all'),
        'currency_filter': request.GET.get('currency', ''),
        'method_filter': request.GET.get('method', ''),
        'program_filter': request.GET.get('program', ''),
        'date_from': request.GET.get('date_from', ''),
        'date_to': request.GET.get('date_to', ''),
        'search_q': request.GET.get('q', '').strip(),
    })


@admin_required
def dashboard_payment_errors_view(request):
    """Dedicated paginated & filterable view of all payment errors with CSV export and Superuser cleanup."""
    _purge_auto_expired_payment_errors(request)
    payment_config = PaymentIntegrationConfig.get_solo()
    qs = _filtered_payment_errors_queryset(request)
    total_matching = qs.count()
    paginator = Paginator(qs, 20)
    page_obj = paginator.get_page(request.GET.get('page'))
    error_rows = [_serialize_payment_error_tx(tx) for tx in page_obj.object_list]

    return render(request, 'dashboard/payment_errors.html', {
        'page_title': 'Payment Errors Diagnostic Log',
        'page_obj': page_obj,
        'error_rows': error_rows,
        'total_matching': total_matching,
        'auto_delete_payment_errors_days': payment_config.auto_delete_payment_errors_days,
        'error_status': request.GET.get('error_status', '') or request.GET.get('status', ''),
        'reason_q': (request.GET.get('reason', '') or request.GET.get('q', '')).strip(),
        'date_from': (request.GET.get('error_date_from', '') or request.GET.get('date_from', '')).strip(),
        'date_to': (request.GET.get('error_date_to', '') or request.GET.get('date_to', '')).strip(),
    })


@admin_required
def export_payment_errors_csv(request):
    """Export filtered payment error records to CSV before clearing."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bohn_payment_errors_log.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Error ID', 'Timestamp', 'Reference', 'State', 'Phone (Masked)',
        'Amount', 'Currency', 'Technical Reason',
    ])

    for tx in _filtered_payment_errors_queryset(request):
        item = _serialize_payment_error_tx(tx)
        writer.writerow([
            item['id'],
            item['time'].strftime('%Y-%m-%d %H:%M:%S') if item['time'] else '',
            item['reference'],
            item['status'],
            item['masked_phone'],
            item['amount'],
            item['currency'],
            item['reason'],
        ])
    return response


def dashboard_payment_errors_delete(request):
    """
    Superuser-only endpoint to delete single, selected, or all failed payment error entries,
    or configure auto-delete retention days.
    - Strictly enforces request.user.is_superuser server-side (HTTP 403 for staff and regular users).
    - Protects financial records: never deletes or alters paid/pending transactions or donations/receipts.
    - Writes an undeletable AuditLog record for every deletion.
    """
    if not request.user.is_authenticated:
        return redirect(f"/accounts/login/?next={request.path}")
    if not request.user.is_superuser:
        raise PermissionDenied('Only the Super Admin (superuser) is permitted to delete payment error records.')
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    next_url = request.POST.get('next', '').strip()
    if next_url not in ('dashboard:donations', 'dashboard:payment_errors') and not next_url.startswith('/dashboard/donations'):
        redirect_target = 'dashboard:donations'
    else:
        redirect_target = next_url

    action = request.POST.get('action', '').strip()

    if action == 'update_auto_delete':
        raw_days = request.POST.get('auto_delete_days', '0').strip()
        try:
            days = max(0, min(3650, int(raw_days)))
        except ValueError:
            messages.error(request, 'Enter a valid whole number of days (0 to disable).')
            return redirect(redirect_target)
        config = PaymentIntegrationConfig.get_solo()
        old_days = config.auto_delete_payment_errors_days
        config.auto_delete_payment_errors_days = days
        config.save(update_fields=['auto_delete_payment_errors_days', 'updated_at'])
        AuditLog.log(
            'PAYMENT_ERRORS_AUTO_DELETE_CONFIGURED',
            actor=request.user,
            target_model='PaymentIntegrationConfig',
            target_id=config.id,
            details=f'Updated auto-delete payment errors threshold from {old_days}d to {days}d.',
            old_values={'auto_delete_payment_errors_days': old_days},
            new_values={'auto_delete_payment_errors_days': days},
            request=request,
            is_protected=True,
        )
        purged = _purge_auto_expired_payment_errors(request)
        if days == 0:
            messages.success(request, 'Automatic deletion of old payment errors is now disabled.')
        else:
            extra = f' ({purged} expired error(s) purged immediately.)' if purged else ''
            messages.success(request, f'Payment errors older than {days} day(s) will be automatically deleted.{extra}')
        return redirect(redirect_target)

    # Require explicit confirmation for all destructive error-deletion actions
    confirm_val = (request.POST.get('confirm_delete') or '').strip().lower()
    if confirm_val not in ('yes', 'true', '1', 'confirm', 'delete'):
        messages.error(request, 'Explicit confirmation is required before permanently deleting payment error records.')
        return redirect(redirect_target)

    safe_base_qs = MpesaTransaction.deletable_errors_queryset().select_related('donation')

    if action == 'delete_single':
        raw_id = (request.POST.get('error_id') or request.POST.get('transaction_id') or '').strip()
        if not raw_id.isdigit():
            messages.error(request, 'Invalid payment error ID specified.')
            return redirect(redirect_target)
        target_id = int(raw_id)
        tx = MpesaTransaction.objects.select_related('donation').filter(pk=target_id).first()
        if not tx:
            messages.warning(request, 'The requested payment error record no longer exists.')
            return redirect(redirect_target)
        if not tx.is_deletable_error:
            AuditLog.log(
                'PAYMENT_ERROR_DELETE_BLOCKED',
                actor=request.user,
                target_model='MpesaTransaction',
                target_id=tx.id,
                details=f'Blocked attempt to delete protected/paid/pending transaction {tx.account_reference} (status={tx.status}).',
                request=request,
                is_protected=True,
            )
            messages.error(request, 'Protected financial record: Paid and pending transactions can never be deleted from the error log.')
            return redirect(redirect_target)

        ref_str = tx.donation.transaction_reference if tx.donation_id else tx.account_reference
        reason_str = (tx.result_desc or '')[:160]
        safe_base_qs.filter(pk=tx.id).delete()
        AuditLog.log(
            'PAYMENT_ERRORS_DELETED',
            actor=request.user,
            target_model='MpesaTransaction',
            target_id=target_id,
            details=f'Deleted 1 payment error entry ({ref_str}, status={tx.status}): {reason_str}',
            old_values={
                'mode': 'delete_single',
                'deleted_count': 1,
                'deleted_ids': [target_id],
                'references': [ref_str],
            },
            request=request,
            is_protected=True,
        )
        messages.success(request, f'Deleted payment error entry for {ref_str}.')
        return redirect(redirect_target)

    elif action == 'delete_selected':
        raw_ids = request.POST.getlist('error_ids')
        clean_ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
        if not clean_ids:
            messages.warning(request, 'Select at least one payment error entry to delete.')
            return redirect(redirect_target)

        requested_txs = list(MpesaTransaction.objects.select_related('donation').filter(pk__in=clean_ids))
        deletable_txs = [tx for tx in requested_txs if tx.is_deletable_error]
        blocked_txs = [tx for tx in requested_txs if not tx.is_deletable_error]

        if not deletable_txs:
            if blocked_txs:
                messages.error(request, 'Protected financial record: Paid and pending transactions can never be deleted from the error log.')
            else:
                messages.warning(request, 'No matching failed payment error entries found to delete.')
            return redirect(redirect_target)

        del_ids = [tx.id for tx in deletable_txs]
        refs = [tx.donation.transaction_reference if tx.donation_id else tx.account_reference for tx in deletable_txs]
        deleted_count = len(del_ids)
        safe_base_qs.filter(pk__in=del_ids).delete()
        AuditLog.log(
            'PAYMENT_ERRORS_DELETED',
            actor=request.user,
            target_model='MpesaTransaction',
            target_id=f'selected:{deleted_count}',
            details=f'Deleted {deleted_count} selected payment error entry/entries: {", ".join(refs[:20])}',
            old_values={
                'mode': 'delete_selected',
                'deleted_count': deleted_count,
                'deleted_ids': del_ids,
                'references': refs[:50],
                'skipped_protected_count': len(blocked_txs),
            },
            request=request,
            is_protected=True,
        )
        msg = f'Deleted {deleted_count} selected payment error record(s).'
        if blocked_txs:
            msg += f' ({len(blocked_txs)} paid/pending transaction(s) were protected and kept.)'
        messages.success(request, msg)
        return redirect(redirect_target)

    elif action == 'clear_all':
        deletable_txs = list(safe_base_qs)
        if not deletable_txs:
            messages.info(request, 'There are no failed payment error entries to clear.')
            return redirect(redirect_target)
        del_ids = [tx.id for tx in deletable_txs]
        refs = [tx.donation.transaction_reference if tx.donation_id else tx.account_reference for tx in deletable_txs]
        deleted_count = len(del_ids)
        safe_base_qs.filter(pk__in=del_ids).delete()
        AuditLog.log(
            'PAYMENT_ERRORS_CLEARED',
            actor=request.user,
            target_model='MpesaTransaction',
            target_id=f'all:{deleted_count}',
            details=f'Cleared all {deleted_count} failed/cancelled/expired payment error record(s): {", ".join(refs[:20])}',
            old_values={
                'mode': 'clear_all',
                'deleted_count': deleted_count,
                'deleted_ids': del_ids[:100],
                'references': refs[:50],
            },
            request=request,
            is_protected=True,
        )
        messages.success(request, f'Cleared all {deleted_count} payment error record(s). All paid and pending financial records remain intact.')
        return redirect(redirect_target)

    messages.error(request, 'Unknown payment error action.')
    return redirect(redirect_target)


@admin_required
def dashboard_donation_status_update(request, donation_id):
    """
    Manual payment reconciliation requiring a mandatory audit reason
    (primarily for verified bank wire transfers or bank statement clearance).
    """
    if request.method == 'POST':
        donation = get_object_or_404(Donation, pk=donation_id)
        new_status = request.POST.get('status')
        reason = request.POST.get('reason', '').strip()
        manual_ref = request.POST.get('mpesa_receipt_number', '').strip()

        if new_status not in dict(Donation.STATUS_CHOICES):
            messages.error(request, 'Invalid donation status requested.')
            return redirect('dashboard:donations')

        if not reason or len(reason) < 5:
            messages.error(request, 'A clear reconciliation reason (min 5 characters) is mandatory for audit compliance.')
            return redirect('dashboard:donations')

        old_status = donation.status
        donation.status = new_status
        donation.reconciled_by = request.user
        donation.reconciled_at = timezone.now()
        donation.reconciliation_reason = reason

        if new_status == Donation.STATUS_COMPLETED:
            donation.confirmed_at = donation.confirmed_at or timezone.now()
            if manual_ref:
                donation.mpesa_receipt_number = manual_ref[:40]
            donation.failure_reason = ''
            donation.assign_receipt_number(save=False)
        elif new_status == Donation.STATUS_FAILED:
            donation.failure_reason = reason

        donation.save()

        AuditLog.log(
            'DONATION_RECONCILED',
            actor=request.user,
            target_model='Donation',
            target_id=donation.id,
            details=f'{donation.transaction_reference}: {old_status} -> {new_status}. Reason: {reason}',
            request=request,
        )

        if new_status == Donation.STATUS_COMPLETED:
            send_donation_fulfillment(donation, request=request)

        messages.success(
            request,
            f'Donation {donation.transaction_reference} reconciled as {donation.get_status_display()} (Receipt: {donation.receipt_number or "N/A"}).',
        )
    return redirect('dashboard:donations')


@admin_required
def dashboard_donation_requery(request, donation_id):
    """Actively re-query Safaricom Daraja STK Status API or PayPal Orders v2 API for a pending donation."""
    if request.method == 'POST':
        donation = get_object_or_404(Donation, pk=donation_id, is_deleted=False)
        if donation.payment_method == Donation.PAYPAL:
            new_status, msg = recheck_paypal_order(donation, request=request)
            AuditLog.log(
                'PAYPAL_ORDER_REQUERY',
                actor=request.user,
                target_model='Donation',
                target_id=str(donation.id),
                details=f'{donation.transaction_reference} -> {new_status}: {msg}',
                request=request,
            )
            messages.info(request, f'PayPal re-check result ({new_status}): {msg}')
            return redirect('dashboard:donations')

        if donation.payment_method != Donation.MPESA:
            messages.warning(request, f'Live re-query is supported for M-Pesa and PayPal donations only.')
            return redirect('dashboard:donations')

        latest_tx = donation.mpesa_transactions.filter(checkout_request_id__gt='').order_by('-created_at').first()
        if not latest_tx:
            messages.warning(request, f'No Daraja CheckoutRequestID found for {donation.transaction_reference}.')
            return redirect('dashboard:donations')

        try:
            new_status, msg = query_stk_status(latest_tx, request=request)
            AuditLog.log(
                'MPESA_STATUS_REQUERY',
                actor=request.user,
                target_model='MpesaTransaction',
                target_id=latest_tx.id,
                details=f'{donation.transaction_reference} -> {new_status}: {msg}',
                request=request,
            )
            messages.info(request, f'Daraja query result ({new_status}): {msg}')
        except DarajaError as exc:
            messages.error(request, f'Daraja status query error: {exc}')
    return redirect('dashboard:donations')


@admin_required
def dashboard_transparency_toggle(request, doc_id):
    """Toggle visibility of a transparency document."""
    if request.method == 'POST':
        doc = get_object_or_404(TransparencyDocument, pk=doc_id)
        doc.is_active = not doc.is_active
        doc.save(update_fields=['is_active'])
        messages.success(request, f'Document "{doc.title}" visibility toggled.')
    return redirect('dashboard:donations')


@admin_required
def dashboard_transparency_delete(request, doc_id):
    """Permanently delete a transparency document."""
    if request.method == 'POST':
        doc = get_object_or_404(TransparencyDocument, pk=doc_id)
        title = doc.title
        doc.delete()
        AuditLog.log('TRANSPARENCY_DOC_DELETED', actor=request.user, target_model='TransparencyDocument', target_id=doc_id, details=title, request=request)
        messages.success(request, f'Document "{title}" was deleted.')
    return redirect('dashboard:donations')


@admin_required
def export_donations_csv(request):
    """Export filtered donation ledger to CSV format with receipt & M-Pesa reconciliation columns."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bohn_donations_ledger.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Receipt No', 'Transaction Reference', 'M-Pesa Receipt No', 'Donor Name', 'Donor Email',
        'Country', 'Amount', 'Currency', 'Payment Method', 'M-Pesa Phone',
        'Frequency', 'Dedicated Program', 'Status', 'Confirmed At', 'Created At',
    ])

    for d in _filtered_donations_queryset(request):
        writer.writerow([
            d.receipt_number or '',
            d.transaction_reference,
            d.mpesa_receipt_number or '',
            d.donor_name,
            d.donor_email,
            d.donor_country,
            d.amount,
            d.currency,
            d.get_payment_method_display(),
            d.mpesa_phone,
            d.get_frequency_display(),
            d.dedicated_program.title if d.dedicated_program else 'General Fund',
            d.get_status_display(),
            d.confirmed_at.strftime('%Y-%m-%d %H:%M') if d.confirmed_at else '',
            d.created_at.strftime('%Y-%m-%d %H:%M'),
        ])

    return response


@admin_required
def export_donations_excel(request):
    """Export Excel (.xlsx) financial reconciliation workbook matching official receipt numbers."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Reconciliation Ledger'

    headers = [
        'Sequential Receipt No', 'Transaction Ref', 'M-Pesa Receipt No', 'CheckoutRequestID',
        'Donor Name', 'Donor Email', 'Phone', 'Country', 'Amount', 'Currency',
        'Payment Method', 'Frequency', 'Dedicated Program', 'Status',
        'Confirmed At', 'Created At', 'Reconciled By', 'Reconciliation Reason',
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    header_font = Font(color='FFFFFF', bold=True)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font

    for d in _filtered_donations_queryset(request):
        latest_tx = d.mpesa_transactions.first()
        ws.append([
            d.receipt_number or '',
            d.transaction_reference,
            d.mpesa_receipt_number or (latest_tx.mpesa_receipt_number if latest_tx else ''),
            latest_tx.checkout_request_id if latest_tx else d.gateway_session_id,
            d.donor_name,
            d.donor_email,
            d.mpesa_phone,
            d.donor_country,
            float(d.amount),
            d.currency,
            d.get_payment_method_display(),
            d.get_frequency_display(),
            d.dedicated_program.title if d.dedicated_program else 'General Fund',
            d.get_status_display(),
            d.confirmed_at.strftime('%Y-%m-%d %H:%M:%S') if d.confirmed_at else '',
            d.created_at.strftime('%Y-%m-%d %H:%M:%S'),
            d.reconciled_by.username if d.reconciled_by else '',
            d.reconciliation_reason,
        ])

    for col in ws.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 3, 12), 42)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    response = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="bohn_reconciliation_ledger.xlsx"'
    return response


# ==========================================
# MEMBER PORTAL — "MY DONATIONS" VIEWS
# ==========================================

def mask_phone_tail(phone: str) -> str:
    """Mask phone number showing only the last 3 digits (e.g. •••• ••• 468)."""
    import re
    digits = re.sub(r'\D+', '', str(phone or '').strip())
    if not digits:
        return '—'
    if len(digits) <= 3:
        return digits
    return f'•••• ••• {digits[-3:]}'


def _verified_user_phone_variants(user) -> list[str]:
    profile = getattr(user, 'profile', None)
    raw_phone = (profile.phone if profile else '') or ''
    if not raw_phone.strip():
        return []
    variants = set()
    try:
        norm = normalize_kenyan_phone(raw_phone)
        variants.add(norm)
        if norm.startswith('254') and len(norm) == 12:
            variants.add('0' + norm[3:])
            variants.add('+' + norm)
    except ValueError:
        pass
    return list(variants)


def get_claimable_donations_queryset(user):
    """
    Return earlier unlinked donations (user__isnull=True) that strictly match
    the approved user's verified email or verified phone number (never by guessing).
    """
    if not user or not user.is_authenticated:
        return Donation.objects.none()
    profile = getattr(user, 'profile', None)
    if not user.is_superuser and (not profile or profile.status != 'approved'):
        return Donation.objects.none()

    cond = Q(pk__in=[])
    has_match_rule = False
    email = (user.email or '').strip()
    if email:
        cond |= Q(donor_email__iexact=email)
        has_match_rule = True

    phone_variants = _verified_user_phone_variants(user)
    if phone_variants:
        cond |= Q(mpesa_phone__in=phone_variants)
        has_match_rule = True

    if not has_match_rule:
        return Donation.objects.none()

    return Donation.objects.filter(user__isnull=True, is_deleted=False).filter(cond).order_by('-created_at')


def get_claimable_recurring_plans_queryset(user):
    if not user or not user.is_authenticated:
        return RecurringDonationPlan.objects.none()
    profile = getattr(user, 'profile', None)
    if not user.is_superuser and (not profile or profile.status != 'approved'):
        return RecurringDonationPlan.objects.none()

    cond = Q(pk__in=[])
    has_match_rule = False
    email = (user.email or '').strip()
    if email:
        cond |= Q(donor_email__iexact=email)
        has_match_rule = True

    phone_variants = _verified_user_phone_variants(user)
    if phone_variants:
        cond |= Q(mpesa_phone__in=phone_variants)
        has_match_rule = True

    if not has_match_rule:
        return RecurringDonationPlan.objects.none()

    return RecurringDonationPlan.objects.filter(user__isnull=True).filter(cond).order_by('-created_at')


def build_user_donations_summary(user) -> dict:
    """Compute My Donations summary statistics for a logged-in user."""
    base_qs = Donation.objects.filter(user=user, is_deleted=False).select_related('dedicated_program')
    paid_qs = base_qs.filter(status=Donation.STATUS_COMPLETED)
    current_year = timezone.localdate().year
    year_paid_qs = paid_qs.filter(created_at__year=current_year)

    lifetime_kes = paid_qs.filter(currency=Donation.KES).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    lifetime_usd = paid_qs.filter(currency=Donation.USD).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    lifetime_eur = paid_qs.filter(currency=Donation.EUR).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    lifetime_gbp = paid_qs.filter(currency=Donation.GBP).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    this_year_kes = year_paid_qs.filter(currency=Donation.KES).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    this_year_usd = year_paid_qs.filter(currency=Donation.USD).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    this_year_eur = year_paid_qs.filter(currency=Donation.EUR).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    this_year_gbp = year_paid_qs.filter(currency=Donation.GBP).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')

    return {
        'total_count': base_qs.count(),
        'paid_count': paid_qs.count(),
        'pending_count': base_qs.filter(status=Donation.STATUS_PENDING).count(),
        'lifetime_kes': lifetime_kes,
        'lifetime_usd': lifetime_usd,
        'lifetime_eur': lifetime_eur,
        'lifetime_gbp': lifetime_gbp,
        'this_year_kes': this_year_kes,
        'this_year_usd': this_year_usd,
        'this_year_eur': this_year_eur,
        'this_year_gbp': this_year_gbp,
        'current_year': current_year,
        'claimable_count': get_claimable_donations_queryset(user).count(),
    }


def _decorate_user_donation(d: Donation) -> dict:
    latest_tx = d.mpesa_transactions.first()
    tx_status = latest_tx.status if latest_tx else ''
    if d.status == Donation.STATUS_COMPLETED:
        ui_status = 'Paid'
        badge_class = 'bg-emerald-100 dark:bg-emerald-950/70 text-emerald-700 dark:text-emerald-300 border-emerald-300 dark:border-emerald-800'
    elif d.status == Donation.STATUS_REFUNDED:
        ui_status = 'Refunded'
        badge_class = 'bg-purple-100 dark:bg-purple-950/70 text-purple-700 dark:text-purple-300 border-purple-300 dark:border-purple-800'
    elif d.status == Donation.STATUS_PENDING:
        ui_status = 'Pending'
        badge_class = 'bg-amber-100 dark:bg-amber-950/70 text-amber-700 dark:text-amber-300 border-amber-300 dark:border-amber-800'
    elif tx_status == MpesaTransaction.STATUS_CANCELLED or 'cancel' in (d.failure_reason or '').lower():
        ui_status = 'Cancelled'
        badge_class = 'bg-slate-200 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border-slate-300 dark:border-slate-700'
    else:
        ui_status = 'Failed'
        badge_class = 'bg-rose-100 dark:bg-rose-950/70 text-rose-700 dark:text-rose-300 border-rose-300 dark:border-rose-800'

    mpesa_rcpt = d.mpesa_receipt_number or (latest_tx.mpesa_receipt_number if latest_tx else '') or ''
    return {
        'id': d.id,
        'reference': d.transaction_reference,
        'receipt_number': d.receipt_number or '',
        'mpesa_receipt_number': mpesa_rcpt,
        'paypal_capture_id': d.paypal_capture_id or '',
        'paypal_order_id': d.paypal_order_id or '',
        'created_at': d.created_at,
        'confirmed_at': d.confirmed_at,
        'amount': d.amount,
        'currency': d.currency,
        'program_title': d.dedicated_program.title if d.dedicated_program else 'General Fund',
        'method_display': d.get_payment_method_display(),
        'frequency_display': d.get_frequency_display(),
        'masked_phone': mask_phone_tail(d.mpesa_phone),
        'status_code': d.status,
        'ui_status': ui_status,
        'badge_class': badge_class,
        'is_paid': d.status == Donation.STATUS_COMPLETED,
    }


@approved_user_required
def my_donations_view(request):
    """Logged-in user's personal 'My Donations' page with filters, totals, receipts, statement & recurring control."""
    user = request.user
    summary = build_user_donations_summary(user)

    base_qs = (
        Donation.objects.filter(user=user, is_deleted=False)
        .select_related('dedicated_program', 'recurring_plan')
        .prefetch_related('mpesa_transactions')
        .order_by('-created_at')
    )

    year_filter = request.GET.get('year', '').strip()
    if year_filter.isdigit():
        base_qs = base_qs.filter(created_at__year=int(year_filter))

    status_filter = request.GET.get('status', '').strip().lower()
    if status_filter == 'paid' or status_filter == Donation.STATUS_COMPLETED:
        base_qs = base_qs.filter(status=Donation.STATUS_COMPLETED)
    elif status_filter == 'pending':
        base_qs = base_qs.filter(status=Donation.STATUS_PENDING)
    elif status_filter == 'cancelled':
        base_qs = base_qs.filter(
            status=Donation.STATUS_FAILED,
        ).filter(
            Q(mpesa_transactions__status=MpesaTransaction.STATUS_CANCELLED)
            | Q(failure_reason__icontains='cancel')
        ).distinct()
    elif status_filter == 'refunded':
        base_qs = base_qs.filter(status=Donation.STATUS_REFUNDED)
    elif status_filter == 'failed':
        base_qs = base_qs.filter(status=Donation.STATUS_FAILED)

    program_filter = request.GET.get('program', '').strip()
    if program_filter.isdigit():
        base_qs = base_qs.filter(dedicated_program_id=int(program_filter))

    paginator = Paginator(base_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))
    donation_rows = [_decorate_user_donation(d) for d in page_obj.object_list]

    available_years = sorted(
        {
            dt.year
            for dt in Donation.objects.filter(user=user, is_deleted=False).dates('created_at', 'year')
        }
        | {summary['current_year']},
        reverse=True,
    )

    recurring_plans = list(
        RecurringDonationPlan.objects.filter(user=user)
        .select_related('dedicated_program')
        .order_by('-created_at')
    )
    for plan in recurring_plans:
        plan.masked_phone_tail = mask_phone_tail(plan.mpesa_phone)

    return render(request, 'accounts/my_donations.html', {
        'summary': summary,
        'page_obj': page_obj,
        'donation_rows': donation_rows,
        'recurring_plans': recurring_plans,
        'available_years': available_years,
        'programs': Program.objects.filter(is_active=True).order_by('title'),
        'year_filter': year_filter,
        'status_filter': status_filter,
        'program_filter': program_filter,
        'statement_year': int(year_filter) if year_filter.isdigit() else summary['current_year'],
    })


@approved_user_required
def claim_my_donations_view(request):
    """Safely attach earlier unlinked donations matching the user's verified email or phone."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    user = request.user
    claim_qs = get_claimable_donations_queryset(user)
    plan_qs = get_claimable_recurring_plans_queryset(user)

    claimed_ids = list(claim_qs.values_list('id', flat=True))
    plan_ids = list(plan_qs.values_list('id', flat=True))

    if not claimed_ids and not plan_ids:
        messages.info(request, 'No unlinked donations matching your verified email or phone were found.')
        return redirect('accounts:my_donations')

    if claimed_ids:
        Donation.objects.filter(id__in=claimed_ids, user__isnull=True).update(user=user)
    if plan_ids:
        RecurringDonationPlan.objects.filter(id__in=plan_ids, user__isnull=True).update(user=user)

    AuditLog.log(
        'DONATIONS_CLAIMED',
        actor=user,
        target_model='Donation',
        target_id=f'count:{len(claimed_ids)}',
        details=f'User {user.username} claimed {len(claimed_ids)} matching donation(s) and {len(plan_ids)} recurring plan(s).',
        request=request,
    )
    messages.success(
        request,
        f'Attached {len(claimed_ids)} matching earlier donation(s) to your account.',
    )
    return redirect('accounts:my_donations')


@approved_user_required
def my_donation_receipt_pdf_view(request, donation_id):
    """Download official PDF receipt for a paid donation owned by the logged-in user (server-side ownership check)."""
    donation = get_object_or_404(Donation, pk=donation_id, is_deleted=False)
    if donation.user_id != request.user.id and not _is_admin_user(request.user):
        raise PermissionDenied("You do not have permission to access another person's donation receipt.")
    if donation.status != Donation.STATUS_COMPLETED:
        raise PermissionDenied("Official receipts are only available for paid/completed donations.")

    verify_url = request.build_absolute_uri(donation.get_receipt_url())
    pdf_bytes = build_receipt_pdf_bytes(donation, verification_url=verify_url)
    filename = f'{donation.receipt_number or donation.transaction_reference}.pdf'
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@approved_user_required
def my_donation_resend_receipt_view(request, donation_id):
    """Resend a paid donation's PDF receipt to the logged-in user's email address."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    donation = get_object_or_404(Donation, pk=donation_id, is_deleted=False)
    if donation.user_id != request.user.id and not _is_admin_user(request.user):
        raise PermissionDenied("You do not have permission to resend another person's donation receipt.")
    if donation.status != Donation.STATUS_COMPLETED:
        messages.error(request, 'Receipts can only be emailed for paid donations.')
        return redirect('accounts:my_donations')

    recipient_email = (request.user.email or donation.donor_email or '').strip()
    if not recipient_email:
        messages.error(request, 'No email address is configured on your profile.')
        return redirect('accounts:my_donations')

    from mailer.services import send_templated_email

    verify_url = request.build_absolute_uri(donation.get_receipt_url())
    pdf_bytes = build_receipt_pdf_bytes(donation, verification_url=verify_url)
    receipt_code = donation.receipt_number or donation.transaction_reference
    attachments = [(f'{receipt_code}.pdf', pdf_bytes, 'application/pdf')]

    sent = send_templated_email(
        template_key='donation_receipt',
        recipient=recipient_email,
        context={
            'name': request.user.get_full_name() or donation.donor_name,
            'amount': f'{donation.currency} {donation.amount:,.2f}',
            'reference': donation.transaction_reference,
            'receipt_number': receipt_code,
            'mpesa_receipt': donation.mpesa_receipt_number or 'N/A',
            'payment_method': donation.get_payment_method_display(),
            'receipt_url': verify_url,
        },
        attachments=attachments,
        async_send=False,
    )
    if sent:
        donation.receipt_email_sent_at = timezone.now()
        donation.save(update_fields=['receipt_email_sent_at'])
        messages.success(request, f'Receipt {receipt_code} has been sent to {recipient_email}.')
    else:
        messages.warning(request, f'Receipt {receipt_code} was queued for {recipient_email}.')
    return redirect('accounts:my_donations')


@approved_user_required
def my_annual_statement_pdf_view(request, year=None):
    """Download an official ReportLab PDF Annual Donation Statement for the logged-in user."""
    raw_year = str(year or request.GET.get('year') or timezone.localdate().year).strip()
    try:
        target_year = int(raw_year)
    except ValueError:
        target_year = timezone.localdate().year

    paid_donations = list(
        Donation.objects.filter(
            user=request.user,
            status=Donation.STATUS_COMPLETED,
            is_deleted=False,
            created_at__year=target_year,
        )
        .select_related('dedicated_program')
        .order_by('created_at')
    )
    pdf_bytes = build_annual_statement_pdf_bytes(request.user, paid_donations, target_year)
    filename = f'beacons_annual_statement_{request.user.username}_{target_year}.pdf'
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@approved_user_required
def my_recurring_plan_action_view(request, plan_id):
    """Allow a logged-in donor to pause, resume, or cancel their own recurring giving plan."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    plan = get_object_or_404(RecurringDonationPlan, pk=plan_id)
    if plan.user_id != request.user.id and not _is_admin_user(request.user):
        raise PermissionDenied("You do not have permission to modify another person's recurring plan.")

    action = (request.POST.get('action') or '').strip().lower()
    if action == 'pause':
        if plan.paypal_subscription_id:
            sync_ok, sync_msg = sync_paypal_subscription_action(plan, 'pause')
            if not sync_ok:
                messages.warning(request, f'Plan paused locally; PayPal sync note: {sync_msg}')
        plan.status = RecurringDonationPlan.STATUS_PAUSED
        plan.save(update_fields=['status'])
        messages.info(request, 'Your monthly giving plan has been paused.')
    elif action == 'resume':
        if plan.paypal_subscription_id:
            sync_ok, sync_msg = sync_paypal_subscription_action(plan, 'resume')
            if not sync_ok:
                messages.warning(request, f'Plan resumed locally; PayPal sync note: {sync_msg}')
        plan.status = RecurringDonationPlan.STATUS_ACTIVE
        plan.save(update_fields=['status'])
        messages.success(request, 'Your monthly giving plan has been resumed.')
    elif action == 'cancel':
        if plan.paypal_subscription_id:
            sync_ok, sync_msg = sync_paypal_subscription_action(plan, 'cancel')
            if not sync_ok:
                messages.warning(request, f'Plan cancelled locally; PayPal sync note: {sync_msg}')
        plan.status = RecurringDonationPlan.STATUS_CANCELLED
        plan.save(update_fields=['status'])
        messages.info(request, 'Your monthly giving plan has been cancelled.')
    else:
        messages.error(request, 'Invalid recurring plan action.')
    return redirect('accounts:my_donations')


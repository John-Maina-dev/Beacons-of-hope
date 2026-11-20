import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def poll_pending_mpesa_transactions(self):
    """
    Periodic fallback task:
    1. Queries Safaricom STK Status Query API for any M-Pesa transaction still Pending > 60s.
    2. Expires transactions older than configured timeout without verified settlement.
    3. Sends urgent admin alert if multiple pending failures/stalls accumulate.
    """
    from donations.models import Donation, MpesaTransaction, PaymentIntegrationConfig
    from donations.mpesa import DarajaError, _alert_admins_payment_issue, query_stk_status

    config = PaymentIntegrationConfig.get_solo()
    now = timezone.now()
    query_cutoff = now - timedelta(seconds=60)
    expiry_cutoff = now - timedelta(minutes=config.mpesa_pending_timeout_minutes or 15)

    # 1. Expire stale transactions past configured timeout
    stale_txs = MpesaTransaction.objects.filter(
        status__in=[MpesaTransaction.STATUS_INITIATED, MpesaTransaction.STATUS_PENDING],
        created_at__lt=expiry_cutoff,
    ).select_related('donation')

    expired_count = 0
    for tx in stale_txs:
        tx.status = MpesaTransaction.STATUS_EXPIRED
        tx.result_desc = f'Transaction expired after {config.mpesa_pending_timeout_minutes} minutes without Safaricom confirmation.'
        tx.save(update_fields=['status', 'result_desc', 'updated_at'])
        if tx.donation.status == Donation.STATUS_PENDING:
            tx.donation.status = Donation.STATUS_FAILED
            tx.donation.failure_reason = tx.result_desc
            tx.donation.save(update_fields=['status', 'failure_reason'])
        expired_count += 1

    if expired_count:
        _alert_admins_payment_issue(
            'M-Pesa Pending Timeout Alert',
            f'{expired_count} M-Pesa STK Push attempt(s) expired after {config.mpesa_pending_timeout_minutes} minutes without callback/confirmation.',
        )

    # 2. Poll active transactions stuck pending > 60 seconds
    pending_txs = (
        MpesaTransaction.objects.filter(
            status=MpesaTransaction.STATUS_PENDING,
            checkout_request_id__gt='',
            created_at__lte=query_cutoff,
            created_at__gte=expiry_cutoff,
        )
        .exclude(last_queried_at__gte=now - timedelta(seconds=45))
        .order_by('created_at')[:25]
    )

    queried = 0
    for tx in pending_txs:
        try:
            query_stk_status(tx)
            queried += 1
        except DarajaError as exc:
            logger.warning('Daraja status poll failed for %s: %s', tx.checkout_request_id, exc)
            _alert_admins_payment_issue('M-Pesa Polling Error', f'Status query failed for {tx.account_reference}: {exc}')

    return {'expired': expired_count, 'queried': queried}


@shared_task(bind=True, max_retries=2, default_retry_delay=60)
def poll_pending_paypal_orders(self):
    """
    Periodic fallback task for PayPal Orders v2 & Subscriptions:
    1. Re-checks pending PayPal donations (> 60s old) against PayPal API.
       If an order is APPROVED, server-side capture completes it automatically.
    2. After a final re-check, marks abandoned unpaid PayPal orders older than 60 minutes as failed.
    """
    from donations.models import Donation, PaymentIntegrationConfig
    from donations.paypal import recheck_paypal_order

    config = PaymentIntegrationConfig.get_solo()
    if not config.is_paypal_active():
        return {'skipped': True, 'checked': 0, 'completed': 0, 'expired': 0}

    now = timezone.now()
    check_cutoff = now - timedelta(seconds=60)
    expiry_cutoff = now - timedelta(minutes=60)

    pending_orders = (
        Donation.objects.filter(
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
            is_deleted=False,
            created_at__lte=check_cutoff,
        )
        .exclude(paypal_order_id='', gateway_session_id='')
        .order_by('created_at')[:30]
    )

    checked = 0
    completed = 0
    expired = 0
    for donation in pending_orders:
        try:
            new_status, _note = recheck_paypal_order(donation)
            checked += 1
            donation.refresh_from_db()
            if donation.status == Donation.STATUS_COMPLETED:
                completed += 1
                continue
            if donation.status == Donation.STATUS_PENDING and donation.created_at < expiry_cutoff:
                donation.status = Donation.STATUS_FAILED
                donation.failure_reason = 'PayPal checkout session expired after 60 minutes without approval.'
                donation.save(update_fields=['status', 'failure_reason'])
                expired += 1
        except Exception as exc:
            logger.warning('PayPal pending order re-check failed for %s: %s', donation.transaction_reference, exc)

    return {'checked': checked, 'completed': completed, 'expired': expired}


@shared_task(bind=True, max_retries=2, default_retry_delay=120)
def send_monthly_recurring_reminders(self):
    """
    Sends email (and optional Africa's Talking SMS) reminders for due monthly
    recurring plans with a one-tap link to trigger M-Pesa STK Push or pause/cancel.
    Never automatically debits M-Pesa without user PIN confirmation.
    """
    from donations.models import PaymentIntegrationConfig, RecurringDonationPlan
    from donations.sms import send_africastalking_sms
    from mailer.services import send_templated_email

    config = PaymentIntegrationConfig.get_solo()
    today = timezone.localdate()
    recent_cutoff = timezone.now() - timedelta(days=25)

    due_plans = RecurringDonationPlan.objects.filter(
        status=RecurringDonationPlan.STATUS_ACTIVE,
        next_due_date__lte=today,
    ).exclude(last_reminded_at__gte=recent_cutoff)

    base_url = config.get_callback_base_url()
    sent_count = 0

    for plan in due_plans:
        manage_rel = plan.get_manage_url()
        manage_url = f'{base_url.rstrip("/")}{manage_rel}' if base_url else manage_rel

        emailed = send_templated_email(
            template_key='recurring_donation_reminder',
            recipient=plan.donor_email,
            context={
                'name': plan.donor_name,
                'amount': f'{plan.currency} {plan.amount:,.2f}',
                'manage_url': manage_url,
            },
            async_send=False,
        )

        if config.at_sms_enabled and plan.mpesa_phone:
            sms_body = (
                f'Hi {plan.donor_name}, your monthly {plan.currency} {plan.amount:,.0f} gift reminder '
                f'from {config.organization_legal_name}: {manage_url}'
            )
            send_africastalking_sms(plan.mpesa_phone, sms_body)

        if emailed:
            plan.last_reminded_at = timezone.now()
            plan.next_due_date = today + timedelta(days=30)
            plan.save(update_fields=['last_reminded_at', 'next_due_date'])
            sent_count += 1

    return {'reminders_sent': sent_count}


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def dispatch_email_task(self, recipient: str, subject: str, html_body: str, text_body: str = '', attachments_b64=None, sender_user_id=None):
    """Celery task wrapper around mailer worker with retry tracking and JSON-safe base64 attachments."""
    import base64
    from django.contrib.auth.models import User
    from mailer.services import _deliver_email_worker

    decoded_attachments = []
    for item in attachments_b64 or []:
        if isinstance(item, (list, tuple)) and len(item) == 3:
            fname, b64_data, mime = item
            decoded_attachments.append((fname, base64.b64decode(b64_data.encode('ascii')), mime))

    sender_user = User.objects.filter(pk=sender_user_id).first() if sender_user_id else None
    ok = _deliver_email_worker(
        recipient=recipient,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
        attachments=decoded_attachments or None,
        sender_user=sender_user,
        max_retries=1,
    )
    if not ok:
        raise self.retry(exc=RuntimeError(f'Email delivery failed for {recipient}'))
    return True

import os
import secrets
import uuid

from django.conf import settings
from django.contrib.auth.models import User
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone

from programs.models import Program
from .crypto import decrypt_payment_secret, encrypt_payment_secret, mask_payment_secret


def _clean_mpesa_setting(raw: str) -> str:
    """Strip whitespace, newlines, and accidental surrounding quotes from M-Pesa settings."""
    if not raw:
        return ''
    val = str(raw).replace('\r', '').replace('\n', '').strip()
    while len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    return val


def _get_env_or_setting(key: str, default: str = '') -> str:
    """Read from django.conf.settings if overridden/present, otherwise os.environ."""
    if hasattr(settings, '_wrapped') and getattr(settings._wrapped, '__class__', None).__name__ == 'UserSettingsHolder':
        if hasattr(settings._wrapped, key):
            return _clean_mpesa_setting(getattr(settings, key, default))
    return _clean_mpesa_setting(os.environ.get(key, getattr(settings, key, default)))


class PaymentIntegrationConfig(models.Model):
    """
    Singleton configuration for live payment gateways, Safaricom Daraja STK Push,
    Africa's Talking SMS, and official organization receipt metadata.
    All API secrets are encrypted with Fernet at rest and never exposed in full.
    """

    ENV_SANDBOX = 'sandbox'
    ENV_PRODUCTION = 'production'
    ENV_CHOICES = [
        (ENV_SANDBOX, 'Sandbox (Testing)'),
        (ENV_PRODUCTION, 'Production (Live)'),
    ]

    TX_PAYBILL = 'CustomerPayBillOnline'
    TX_BUYGOODS = 'CustomerBuyGoodsOnline'
    TX_TYPE_CHOICES = [
        (TX_PAYBILL, 'PayBill (CustomerPayBillOnline)'),
        (TX_BUYGOODS, 'Buy Goods Till (CustomerBuyGoodsOnline)'),
    ]

    PAYPAL_SANDBOX = 'sandbox'
    PAYPAL_LIVE = 'live'
    PAYPAL_ENV_CHOICES = [
        (PAYPAL_SANDBOX, 'Sandbox'),
        (PAYPAL_LIVE, 'Live Production'),
    ]

    # M-Pesa Daraja Configuration
    mpesa_enabled = models.BooleanField(default=False, help_text='Enable live Safaricom M-Pesa STK Push checkout')
    mpesa_environment = models.CharField(max_length=15, choices=ENV_CHOICES, default=ENV_SANDBOX)
    mpesa_transaction_type = models.CharField(max_length=30, choices=TX_TYPE_CHOICES, default=TX_PAYBILL)
    mpesa_shortcode = models.CharField(max_length=20, blank=True, help_text='PayBill or Head Office ShortCode')
    mpesa_store_number = models.CharField(max_length=20, blank=True, help_text='Till Number (for Buy Goods if different from Head Office ShortCode)')
    mpesa_consumer_key_encrypted = models.TextField(blank=True)
    mpesa_consumer_secret_encrypted = models.TextField(blank=True)
    mpesa_passkey_encrypted = models.TextField(blank=True)
    mpesa_callback_token_encrypted = models.TextField(blank=True)
    mpesa_callback_base_url = models.URLField(blank=True, help_text='Public HTTPS domain receiving Daraja callbacks, e.g. https://beaconsofhope.org')
    mpesa_account_ref_prefix = models.CharField(max_length=10, default='BOHN')
    mpesa_min_kes_amount = models.PositiveIntegerField(default=10)
    mpesa_pending_timeout_minutes = models.PositiveIntegerField(default=15)
    mpesa_callback_allowed_ips = models.TextField(blank=True, help_text='Optional comma-separated Safaricom server IPs for extra callback hardening')

    # Optional manual PayBill / Till display on /donate/ (never hardcoded)
    manual_paybill_number = models.CharField(max_length=30, blank=True)
    manual_paybill_account = models.CharField(max_length=40, blank=True)
    manual_till_number = models.CharField(max_length=30, blank=True)

    # Bank Wire Instructions (never hardcoded)
    bank_enabled = models.BooleanField(default=True)
    bank_name = models.CharField(max_length=120, blank=True)
    bank_branch = models.CharField(max_length=120, blank=True)
    bank_account_name = models.CharField(max_length=150, blank=True)
    bank_account_number = models.CharField(max_length=60, blank=True)
    bank_swift_code = models.CharField(max_length=30, blank=True)

    # Card Payments Coming-Soon Toggle (direct card gateway not active in Kenya)
    show_card_coming_soon = models.BooleanField(
        default=False,
        help_text='If enabled, displays a clear "Card payments coming soon" note on the donation page while no direct card gateway is configured.',
    )

    # PayPal Orders v2 & Subscriptions Checkout
    paypal_enabled = models.BooleanField(default=False)
    paypal_environment = models.CharField(max_length=15, choices=PAYPAL_ENV_CHOICES, default=PAYPAL_SANDBOX)
    paypal_client_id = models.CharField(max_length=200, blank=True)
    paypal_client_secret_encrypted = models.TextField(blank=True)
    paypal_webhook_id = models.CharField(max_length=120, blank=True)
    paypal_currency = models.CharField(
        max_length=4,
        default='USD',
        help_text='Default PayPal currency (USD or EUR; PayPal does not support KES).',
    )

    # Africa's Talking Optional SMS Receipts & Reminders
    at_sms_enabled = models.BooleanField(default=False)
    at_environment = models.CharField(max_length=15, choices=ENV_CHOICES, default=ENV_SANDBOX)
    at_username = models.CharField(max_length=100, blank=True)
    at_api_key_encrypted = models.TextField(blank=True)
    at_sender_id = models.CharField(max_length=20, blank=True)

    # Official Organization Receipt Metadata (replaces any template defaults)
    organization_legal_name = models.CharField(max_length=150, default='Beacons of Hope Network')
    organization_registration_number = models.CharField(max_length=100, blank=True, help_text='Official NGO / CBO registration number printed on receipts')
    organization_physical_address = models.CharField(max_length=255, blank=True)
    receipt_contact_email = models.EmailField(blank=True)
    receipt_signatory_name = models.CharField(max_length=120, default='Finance Directorate')
    receipt_signatory_title = models.CharField(max_length=120, default='Authorised Signatory')
    receipt_sequence_prefix = models.CharField(max_length=10, default='RCT')

    # Fraud & Velocity Thresholds
    max_attempts_per_hour_per_ip = models.PositiveIntegerField(default=12)
    auto_delete_payment_errors_days = models.PositiveIntegerField(
        default=0,
        help_text='Auto-delete failed/cancelled/expired payment error records older than N days (0 = disabled).',
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Payment & Gateway Integrations'
        verbose_name_plural = 'Payment & Gateway Integrations'

    def __str__(self):
        return f'Payment Integrations ({self.get_mpesa_environment_display()})'

    @classmethod
    def get_solo(cls):
        obj = cls.objects.first()
        if not obj:
            raw_min = _get_env_or_setting('MPESA_MIN_AMOUNT') or _get_env_or_setting('MPESA_MIN_KES_AMOUNT') or '10'
            try:
                min_amt = max(1, int(raw_min))
            except ValueError:
                min_amt = 10
            obj = cls.objects.create(
                mpesa_environment=_get_env_or_setting('MPESA_ENV', cls.ENV_SANDBOX) or cls.ENV_SANDBOX,
                mpesa_transaction_type=_get_env_or_setting('MPESA_TRANSACTION_TYPE', cls.TX_PAYBILL) or cls.TX_PAYBILL,
                mpesa_shortcode=_get_env_or_setting('MPESA_SHORTCODE', ''),
                mpesa_store_number=_get_env_or_setting('MPESA_STORE_NUMBER', ''),
                mpesa_callback_base_url=_get_env_or_setting('MPESA_CALLBACK_BASE_URL', ''),
                mpesa_min_kes_amount=min_amt,
                paypal_environment=_get_env_or_setting('PAYPAL_ENV', cls.PAYPAL_SANDBOX) or cls.PAYPAL_SANDBOX,
                paypal_client_id=_get_env_or_setting('PAYPAL_CLIENT_ID', ''),
                paypal_webhook_id=_get_env_or_setting('PAYPAL_WEBHOOK_ID', ''),
                paypal_currency=(_get_env_or_setting('PAYPAL_CURRENCY', 'USD').upper() or 'USD')[:4],
                at_username=_get_env_or_setting('AT_USERNAME', ''),
                at_sender_id=_get_env_or_setting('AT_SENDER_ID', ''),
            )
        return obj

    def is_mpesa_active(self) -> bool:
        """Return True if enabled in dashboard OR if full Daraja credentials are present in .env."""
        if self.mpesa_enabled:
            return True
        return bool(
            _get_env_or_setting('MPESA_CONSUMER_KEY')
            and _get_env_or_setting('MPESA_CONSUMER_SECRET')
            and _get_env_or_setting('MPESA_PASSKEY')
        )

    def get_mpesa_environment(self) -> str:
        raw = _clean_mpesa_setting(self.mpesa_environment or _get_env_or_setting('MPESA_ENV', self.ENV_SANDBOX)).lower()
        return raw if raw in (self.ENV_SANDBOX, self.ENV_PRODUCTION) else raw

    def get_mpesa_min_amount(self) -> int:
        raw_env = _get_env_or_setting('MPESA_MIN_AMOUNT') or _get_env_or_setting('MPESA_MIN_KES_AMOUNT')
        if self.mpesa_min_kes_amount and self.mpesa_min_kes_amount != 10:
            return int(self.mpesa_min_kes_amount)
        if raw_env:
            try:
                return max(1, int(raw_env))
            except ValueError:
                pass
        return int(self.mpesa_min_kes_amount or 10)

    # Encrypted setter/getter helpers with .env fallback
    def set_mpesa_consumer_key(self, raw: str):
        cleaned = _clean_mpesa_setting(raw)
        if cleaned:
            self.mpesa_consumer_key_encrypted = encrypt_payment_secret(cleaned)

    def get_mpesa_consumer_key(self) -> str:
        return _clean_mpesa_setting(
            decrypt_payment_secret(self.mpesa_consumer_key_encrypted)
            or _get_env_or_setting('MPESA_CONSUMER_KEY')
        )

    def set_mpesa_consumer_secret(self, raw: str):
        cleaned = _clean_mpesa_setting(raw)
        if cleaned:
            self.mpesa_consumer_secret_encrypted = encrypt_payment_secret(cleaned)

    def get_mpesa_consumer_secret(self) -> str:
        return _clean_mpesa_setting(
            decrypt_payment_secret(self.mpesa_consumer_secret_encrypted)
            or _get_env_or_setting('MPESA_CONSUMER_SECRET')
        )

    def set_mpesa_passkey(self, raw: str):
        cleaned = _clean_mpesa_setting(raw)
        if cleaned:
            self.mpesa_passkey_encrypted = encrypt_payment_secret(cleaned)

    def get_mpesa_passkey(self) -> str:
        return _clean_mpesa_setting(
            decrypt_payment_secret(self.mpesa_passkey_encrypted)
            or _get_env_or_setting('MPESA_PASSKEY')
        )

    def set_mpesa_callback_token(self, raw: str):
        cleaned = _clean_mpesa_setting(raw)
        if cleaned:
            self.mpesa_callback_token_encrypted = encrypt_payment_secret(cleaned)

    def get_or_create_callback_token(self) -> str:
        env_tok = _get_env_or_setting('MPESA_CALLBACK_SECRET') or _get_env_or_setting('MPESA_CALLBACK_TOKEN')
        if self.mpesa_callback_token_encrypted:
            val = _clean_mpesa_setting(decrypt_payment_secret(self.mpesa_callback_token_encrypted))
            if val:
                return val
        if env_tok:
            return env_tok
        generated = secrets.token_urlsafe(24)
        self.mpesa_callback_token_encrypted = encrypt_payment_secret(generated)
        if self.pk:
            type(self).objects.filter(pk=self.pk).update(mpesa_callback_token_encrypted=self.mpesa_callback_token_encrypted)
        else:
            self.save()
        return generated

    def get_mpesa_shortcode(self) -> str:
        return _clean_mpesa_setting(self.mpesa_shortcode or _get_env_or_setting('MPESA_SHORTCODE'))

    def get_mpesa_party_b(self) -> str:
        store_num = _clean_mpesa_setting(self.mpesa_store_number or _get_env_or_setting('MPESA_STORE_NUMBER'))
        if self.mpesa_transaction_type == self.TX_BUYGOODS and store_num:
            return store_num
        return self.get_mpesa_shortcode()

    def get_callback_base_url(self, request=None) -> str:
        db_url = _clean_mpesa_setting(self.mpesa_callback_base_url)
        env_url = _clean_mpesa_setting(_get_env_or_setting('MPESA_CALLBACK_BASE_URL'))
        if env_url.startswith('https://') and (
            not db_url
            or '127.0.0.1' in db_url
            or 'localhost' in db_url.lower()
            or not db_url.startswith('https://')
        ):
            url = env_url
        else:
            url = db_url or env_url
        if url:
            return url.rstrip('/')
        if request is not None:
            return f'{request.scheme}://{request.get_host()}'
        return ''

    def get_allowed_callback_ips(self) -> set[str]:
        raw = (self.mpesa_callback_allowed_ips or os.environ.get('MPESA_CALLBACK_ALLOWED_IPS', '')).strip()
        return {ip.strip() for ip in raw.split(',') if ip.strip()}

    def get_paypal_environment(self) -> str:
        env_raw = _clean_mpesa_setting(
            _get_env_or_setting('PAYPAL_ENV') or self.paypal_environment or self.PAYPAL_SANDBOX
        ).lower()
        # Honor explicit dashboard selection when DB was saved as live/sandbox and no explicit override conflicts
        db_val = _clean_mpesa_setting(self.paypal_environment).lower()
        raw = db_val if db_val in (self.PAYPAL_LIVE, 'production') else env_raw
        if hasattr(settings, '_wrapped') and getattr(settings._wrapped, '__class__', None).__name__ == 'UserSettingsHolder':
            if hasattr(settings._wrapped, 'PAYPAL_ENV'):
                raw = _clean_mpesa_setting(getattr(settings, 'PAYPAL_ENV', self.PAYPAL_SANDBOX)).lower()
        return self.PAYPAL_LIVE if raw in (self.PAYPAL_LIVE, 'production') else self.PAYPAL_SANDBOX

    def get_paypal_base_url(self) -> str:
        return (
            'https://api-m.paypal.com'
            if self.get_paypal_environment() == self.PAYPAL_LIVE
            else 'https://api-m.sandbox.paypal.com'
        )

    def get_paypal_client_id(self) -> str:
        return _clean_mpesa_setting(self.paypal_client_id or _get_env_or_setting('PAYPAL_CLIENT_ID'))

    def set_paypal_client_secret(self, raw: str):
        cleaned = _clean_mpesa_setting(raw)
        if cleaned:
            self.paypal_client_secret_encrypted = encrypt_payment_secret(cleaned)

    def get_paypal_client_secret(self) -> str:
        return _clean_mpesa_setting(
            decrypt_payment_secret(self.paypal_client_secret_encrypted)
            or _get_env_or_setting('PAYPAL_CLIENT_SECRET')
        )

    def get_paypal_webhook_id(self) -> str:
        return _clean_mpesa_setting(self.paypal_webhook_id or _get_env_or_setting('PAYPAL_WEBHOOK_ID'))

    def get_paypal_currency(self) -> str:
        raw = _clean_mpesa_setting(self.paypal_currency or _get_env_or_setting('PAYPAL_CURRENCY', 'USD')).upper()
        if hasattr(settings, '_wrapped') and getattr(settings._wrapped, '__class__', None).__name__ == 'UserSettingsHolder':
            if hasattr(settings._wrapped, 'PAYPAL_CURRENCY'):
                raw = _clean_mpesa_setting(getattr(settings, 'PAYPAL_CURRENCY', 'USD')).upper()
        return raw if raw in ('USD', 'EUR', 'GBP') else 'USD'

    def is_paypal_active(self) -> bool:
        """Return True if PayPal is enabled (or .env has full credentials) and Client ID + Secret are set."""
        has_creds = bool(self.get_paypal_client_id() and self.get_paypal_client_secret())
        if not has_creds:
            return False
        if self.paypal_enabled:
            return True
        return bool(_get_env_or_setting('PAYPAL_CLIENT_ID') and _get_env_or_setting('PAYPAL_CLIENT_SECRET'))

    def get_at_username(self) -> str:
        return (self.at_username or os.environ.get('AT_USERNAME', '')).strip()

    def set_at_api_key(self, raw: str):
        if raw and raw.strip():
            self.at_api_key_encrypted = encrypt_payment_secret(raw)

    def get_at_api_key(self) -> str:
        return decrypt_payment_secret(self.at_api_key_encrypted) or os.environ.get('AT_API_KEY', '').strip()

    def get_at_sender_id(self) -> str:
        return (self.at_sender_id or os.environ.get('AT_SENDER_ID', '')).strip()

    def has_bank_details(self) -> bool:
        return bool(self.bank_enabled and self.bank_name and self.bank_account_number)

    def has_manual_mpesa_details(self) -> bool:
        return bool(self.manual_paybill_number or self.manual_till_number)

    @property
    def masked_secrets(self) -> dict:
        cb_raw = (
            decrypt_payment_secret(self.mpesa_callback_token_encrypted)
            or os.environ.get('MPESA_CALLBACK_SECRET', '').strip()
            or os.environ.get('MPESA_CALLBACK_TOKEN', '').strip()
        )
        return {
            'mpesa_consumer_key': mask_payment_secret(self.get_mpesa_consumer_key()),
            'mpesa_consumer_secret': mask_payment_secret(self.get_mpesa_consumer_secret()),
            'mpesa_passkey': mask_payment_secret(self.get_mpesa_passkey()),
            'mpesa_callback_token': mask_payment_secret(cb_raw),
            'paypal_client_id': mask_payment_secret(self.get_paypal_client_id()),
            'paypal_client_secret': mask_payment_secret(self.get_paypal_client_secret()),
            'paypal_webhook_id': mask_payment_secret(self.get_paypal_webhook_id()),
            'at_api_key': mask_payment_secret(self.get_at_api_key()),
        }


# Alias for MpesaConfiguration singleton access
MpesaConfiguration = PaymentIntegrationConfig


class RecurringDonationPlan(models.Model):
    """
    Monthly recurring giving subscription managed transparently by the donor.
    M-Pesa monthly plans send email/SMS reminders with a one-tap STK Push link
    (never unauthorized background charging).
    """

    STATUS_ACTIVE = 'active'
    STATUS_PAUSED = 'paused'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_ACTIVE, 'Active'),
        (STATUS_PAUSED, 'Paused'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]

    management_token = models.CharField(max_length=64, unique=True, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recurring_donation_plans',
    )
    donor_name = models.CharField(max_length=150)
    donor_email = models.EmailField()
    donor_country = models.CharField(max_length=100, default='Kenya')
    mpesa_phone = models.CharField(max_length=25, blank=True)
    payment_method = models.CharField(max_length=10, default='mpesa')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=4, default='KES')
    dedicated_program = models.ForeignKey(
        Program,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recurring_plans',
    )
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    paypal_plan_id = models.CharField(max_length=120, blank=True)
    paypal_subscription_id = models.CharField(max_length=120, blank=True, db_index=True)
    next_due_date = models.DateField()
    last_reminded_at = models.DateTimeField(null=True, blank=True)
    last_paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Recurring {self.currency} {self.amount} — {self.donor_name} ({self.status})'

    def save(self, *args, **kwargs):
        if not self.management_token:
            self.management_token = secrets.token_urlsafe(24)
        super().save(*args, **kwargs)

    def get_manage_url(self):
        return reverse('donations:recurring_manage', kwargs={'token': self.management_token})


class Donation(models.Model):
    KES, USD, EUR, GBP = 'KES', 'USD', 'EUR', 'GBP'
    CURRENCY_CHOICES = [
        (KES, 'KES — Kenyan Shilling'),
        (USD, 'USD — US Dollar'),
        (EUR, 'EUR — Euro'),
        (GBP, 'GBP — British Pound'),
    ]

    ONE_TIME, MONTHLY = 'one_time', 'monthly'
    FREQUENCY_CHOICES = [
        (ONE_TIME, 'One-Time Contribution'),
        (MONTHLY, 'Monthly Sustaining Gift'),
    ]

    MPESA, CARD, PAYPAL, BANK = 'mpesa', 'card', 'paypal', 'bank'
    PAYMENT_METHOD_CHOICES = [
        (MPESA, 'M-Pesa (Safaricom)'),
        (CARD, 'Card (legacy)'),
        (PAYPAL, 'PayPal'),
        (BANK, 'Direct Wire / Bank Transfer'),
    ]

    STATUS_PENDING = 'pending'
    STATUS_COMPLETED = 'completed'
    STATUS_FAILED = 'failed'
    STATUS_REFUNDED = 'refunded'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending Verification'),
        (STATUS_COMPLETED, 'Completed / Confirmed'),
        (STATUS_FAILED, 'Failed / Cancelled'),
        (STATUS_REFUNDED, 'Refunded'),
    ]

    transaction_reference = models.CharField(max_length=40, unique=True, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='donations',
        help_text='Authenticated member who made or claimed this donation.',
    )
    receipt_number = models.CharField(max_length=40, unique=True, null=True, blank=True)
    mpesa_receipt_number = models.CharField(max_length=40, blank=True, db_index=True)
    idempotency_key = models.CharField(max_length=80, unique=True, null=True, blank=True)
    gateway_session_id = models.CharField(max_length=255, blank=True, db_index=True)
    paypal_order_id = models.CharField(max_length=120, blank=True, db_index=True)
    paypal_capture_id = models.CharField(max_length=120, blank=True, db_index=True)
    paypal_payer_email = models.EmailField(blank=True)
    donor_name = models.CharField(max_length=150)
    donor_email = models.EmailField()
    donor_country = models.CharField(max_length=100, default='Kenya')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=4, choices=CURRENCY_CHOICES, default=KES)
    frequency = models.CharField(max_length=10, choices=FREQUENCY_CHOICES, default=ONE_TIME)
    payment_method = models.CharField(max_length=10, choices=PAYMENT_METHOD_CHOICES, default=MPESA)
    mpesa_phone = models.CharField(max_length=25, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    failure_reason = models.TextField(blank=True)
    dedicated_program = models.ForeignKey(
        Program,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='donations',
        help_text='Optional specific program this donation is earmarked for',
    )
    recurring_plan = models.ForeignKey(
        RecurringDonationPlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='donations',
    )
    receipt_issued = models.BooleanField(default=True)
    donor_message = models.TextField(blank=True, help_text='Words of encouragement or dedication')
    reconciled_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reconciled_donations',
    )
    reconciled_at = models.DateTimeField(null=True, blank=True)
    reconciliation_reason = models.TextField(blank=True)
    receipt_email_sent_at = models.DateTimeField(null=True, blank=True)
    sms_confirmation_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_donations',
    )

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Donation'
        verbose_name_plural = 'Donations'

    def __str__(self):
        return f'{self.transaction_reference} — {self.donor_name} ({self.currency} {self.amount})'

    def soft_delete(self, actor=None):
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by = actor
        self.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by'])

    def restore(self):
        self.is_deleted = False
        self.deleted_at = None
        self.deleted_by = None
        self.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by'])

    def save(self, *args, **kwargs):
        if not self.transaction_reference:
            prefix = 'MPESA' if self.payment_method == self.MPESA else 'DON'
            unique_code = uuid.uuid4().hex[:8].upper()
            self.transaction_reference = f'{prefix}-{unique_code}'
        super().save(*args, **kwargs)

    def assign_receipt_number(self, save: bool = True) -> str:
        """
        Assign a unique sequential receipt number (e.g. RCT-2026-00001) ONLY after
        a donation has cleared payment verification.
        """
        if self.receipt_number:
            return self.receipt_number

        config = PaymentIntegrationConfig.get_solo()
        prefix = (config.receipt_sequence_prefix or 'RCT').strip().upper()
        year = timezone.now().year
        stem = f'{prefix}-{year}-'

        with transaction.atomic():
            latest = (
                Donation.objects.filter(receipt_number__startswith=stem)
                .order_by('-receipt_number')
                .values_list('receipt_number', flat=True)
                .first()
            )
            next_seq = 1
            if latest:
                try:
                    next_seq = int(latest.rsplit('-', 1)[-1]) + 1
                except ValueError:
                    next_seq = Donation.objects.filter(receipt_number__isnull=False).count() + 1

            while Donation.objects.filter(receipt_number=f'{stem}{next_seq:05d}').exists():
                next_seq += 1

            self.receipt_number = f'{stem}{next_seq:05d}'
            if save and self.pk:
                self.save(update_fields=['receipt_number'])
        return self.receipt_number

    def get_receipt_url(self):
        return reverse('donations:receipt', kwargs={'reference': self.transaction_reference})


class MpesaTransaction(models.Model):
    """
    Full Daraja STK Push lifecycle record persisted BEFORE external API dispatch
    and reconciled only via verified Safaricom callback or STK Status Query.
    """

    STATUS_INITIATED = 'Initiated'
    STATUS_PENDING = 'Pending'
    STATUS_PAID = 'Paid'
    STATUS_FAILED = 'Failed'
    STATUS_CANCELLED = 'Cancelled'
    STATUS_EXPIRED = 'Expired'

    STATUS_CHOICES = [
        (STATUS_INITIATED, 'Initiated'),
        (STATUS_PENDING, 'Pending PIN Confirmation'),
        (STATUS_PAID, 'Paid'),
        (STATUS_FAILED, 'Failed'),
        (STATUS_CANCELLED, 'Cancelled by User'),
        (STATUS_EXPIRED, 'Expired'),
    ]

    donation = models.ForeignKey(Donation, on_delete=models.CASCADE, related_name='mpesa_transactions')
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='mpesa_transactions')
    merchant_request_id = models.CharField(max_length=120, blank=True, db_index=True)
    checkout_request_id = models.CharField(max_length=120, blank=True, db_index=True)
    phone_number = models.CharField(max_length=15)
    amount_kes = models.PositiveIntegerField()
    account_reference = models.CharField(max_length=32)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_INITIATED, db_index=True)
    result_code = models.IntegerField(null=True, blank=True)
    result_desc = models.TextField(blank=True)
    mpesa_receipt_number = models.CharField(max_length=40, blank=True, db_index=True)
    transaction_date = models.CharField(max_length=30, blank=True)
    raw_request = models.JSONField(default=dict, blank=True)
    raw_response = models.JSONField(default=dict, blank=True)
    raw_callback = models.JSONField(default=dict, blank=True)
    query_attempts = models.PositiveIntegerField(default=0)
    last_queried_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'M-Pesa STK Transaction'
        verbose_name_plural = 'M-Pesa STK Transactions'

    def __str__(self):
        return f'{self.account_reference} ({self.phone_number}) — KES {self.amount_kes} [{self.status}]'

    @classmethod
    def error_Statuses(cls):
        return [cls.STATUS_FAILED, cls.STATUS_CANCELLED, cls.STATUS_EXPIRED]

    @classmethod
    def deletable_errors_queryset(cls):
        """
        Return only failed/cancelled/expired M-Pesa transaction records that never succeeded
        (no M-Pesa receipt number, and parent donation is not paid/completed and has no receipt number).
        Paid and pending transactions are strictly excluded.
        """
        return (
            cls.objects.filter(
                status__in=[cls.STATUS_FAILED, cls.STATUS_CANCELLED, cls.STATUS_EXPIRED],
                mpesa_receipt_number='',
            )
            .exclude(donation__status=Donation.STATUS_COMPLETED)
            .filter(models.Q(donation__receipt_number__isnull=True) | models.Q(donation__receipt_number=''))
        )

    @property
    def is_deletable_error(self) -> bool:
        if self.status not in (self.STATUS_FAILED, self.STATUS_CANCELLED, self.STATUS_EXPIRED):
            return False
        if (self.mpesa_receipt_number or '').strip():
            return False
        if self.donation_id and (
            self.donation.status == Donation.STATUS_COMPLETED
            or (self.donation.receipt_number or '').strip()
        ):
            return False
        return True


class PaymentWebhookLog(models.Model):
    """Immutable audit log of all incoming payment gateway webhooks and Daraja callbacks."""

    provider = models.CharField(max_length=20, db_index=True)
    event_id = models.CharField(max_length=120, blank=True, db_index=True)
    source_ip = models.CharField(max_length=45, blank=True)
    verified = models.BooleanField(default=False)
    reference = models.CharField(max_length=120, blank=True, db_index=True)
    status_note = models.CharField(max_length=255, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Payment Webhook Audit Log'
        verbose_name_plural = 'Payment Webhook Audit Logs'

    def __str__(self):
        state = 'VERIFIED' if self.verified else 'REJECTED'
        return f'[{self.provider.upper()}] {state} {self.reference} @ {self.created_at:%Y-%m-%d %H:%M}'


class TransparencyDocument(models.Model):
    ANNUAL_REPORT = 'annual_report'
    AUDITED = 'audited_financials'
    BUDGET = 'project_budget'
    SAFEGUARDING = 'safeguarding'
    REGISTRATION = 'registration'

    DOC_TYPE_CHOICES = [
        (ANNUAL_REPORT, 'Annual Activity Report'),
        (AUDITED, 'Audited Financial Statement'),
        (BUDGET, 'Project Budget & Expenditure'),
        (SAFEGUARDING, 'Safeguarding & Anti-Fraud Policy'),
        (REGISTRATION, 'NGO Registration Certificate'),
    ]

    title = models.CharField(max_length=200)
    doc_type = models.CharField(max_length=100, default=AUDITED)
    file = models.FileField(upload_to='transparency/')
    fiscal_year = models.CharField(max_length=20, help_text='e.g. 2025, 2024/25, or All-Time')
    summary = models.TextField(help_text='Brief description of document contents and independent audit notes')
    published_date = models.DateField()
    downloads_count = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-published_date', 'title']
        verbose_name = 'Transparency Document'
        verbose_name_plural = 'Transparency Documents'

    def __str__(self):
        return f'{self.title} ({self.fiscal_year})'

    def get_doc_type_display(self):
        return dict(self.DOC_TYPE_CHOICES).get(self.doc_type, self.doc_type)

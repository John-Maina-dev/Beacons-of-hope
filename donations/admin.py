from django.contrib import admin
from .models import (
    Donation,
    MpesaTransaction,
    PaymentIntegrationConfig,
    PaymentWebhookLog,
    RecurringDonationPlan,
    TransparencyDocument,
)


@admin.register(PaymentIntegrationConfig)
class PaymentIntegrationConfigAdmin(admin.ModelAdmin):
    list_display = ('organization_legal_name', 'mpesa_enabled', 'mpesa_environment', 'paypal_enabled', 'show_card_coming_soon', 'at_sms_enabled', 'updated_at')
    readonly_fields = ('updated_at',)


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display = ('transaction_reference', 'receipt_number', 'donor_name', 'amount', 'currency', 'payment_method', 'status', 'created_at')
    list_filter = ('status', 'currency', 'payment_method', 'frequency')
    search_fields = ('transaction_reference', 'receipt_number', 'mpesa_receipt_number', 'donor_name', 'donor_email', 'mpesa_phone')
    readonly_fields = ('transaction_reference', 'receipt_number', 'created_at')


@admin.register(MpesaTransaction)
class MpesaTransactionAdmin(admin.ModelAdmin):
    list_display = ('account_reference', 'phone_number', 'amount_kes', 'status', 'mpesa_receipt_number', 'checkout_request_id', 'created_at')
    list_filter = ('status',)
    search_fields = ('account_reference', 'phone_number', 'checkout_request_id', 'merchant_request_id', 'mpesa_receipt_number')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(PaymentWebhookLog)
class PaymentWebhookLogAdmin(admin.ModelAdmin):
    list_display = ('provider', 'verified', 'reference', 'source_ip', 'status_note', 'created_at')
    list_filter = ('provider', 'verified')
    search_fields = ('reference', 'status_note', 'source_ip')
    readonly_fields = ('provider', 'source_ip', 'verified', 'reference', 'status_note', 'payload', 'created_at')


@admin.register(RecurringDonationPlan)
class RecurringDonationPlanAdmin(admin.ModelAdmin):
    list_display = ('donor_name', 'donor_email', 'amount', 'currency', 'payment_method', 'status', 'next_due_date')
    list_filter = ('status', 'payment_method', 'currency')
    search_fields = ('donor_name', 'donor_email', 'mpesa_phone')


@admin.register(TransparencyDocument)
class TransparencyDocumentAdmin(admin.ModelAdmin):
    list_display = ('title', 'doc_type', 'fiscal_year', 'published_date', 'downloads_count', 'is_active')
    list_filter = ('doc_type', 'is_active')
    search_fields = ('title', 'summary', 'fiscal_year')

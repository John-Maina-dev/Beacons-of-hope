import uuid
from decimal import Decimal

from django import forms
from programs.models import Program
from .models import Donation, PaymentIntegrationConfig, TransparencyDocument
from .mpesa import normalize_kenyan_phone, validate_mpesa_kes_amount


class DonationForm(forms.ModelForm):
    # Honeypot anti-spam field
    bot_honey = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={'class': 'hidden', 'tabindex': '-1', 'autocomplete': 'off'}),
    )
    idempotency_key = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )

    class Meta:
        model = Donation
        fields = [
            'donor_name', 'donor_email', 'donor_country', 'amount',
            'currency', 'frequency', 'payment_method', 'mpesa_phone',
            'dedicated_program', 'donor_message',
        ]
        widgets = {
            'donor_name': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Your Full Name or "Anonymous"',
                'required': True,
            }),
            'donor_email': forms.EmailInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'email@example.com (for official PDF receipt)',
                'required': True,
            }),
            'donor_country': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Kenya, United States, United Kingdom, etc.',
                'required': True,
            }),
            'amount': forms.NumberInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-lg font-extrabold focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Amount',
                'step': 'any',
                'min': '1',
                'required': True,
            }),
            'currency': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm font-bold focus:ring-2 focus:ring-brand-500',
            }),
            'frequency': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'payment_method': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm font-semibold focus:ring-2 focus:ring-brand-500',
            }),
            'mpesa_phone': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': '07XXXXXXXX or 2547XXXXXXXX (Safaricom)',
            }),
            'dedicated_program': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'donor_message': forms.Textarea(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 3,
                'placeholder': 'Leave a brief message or dedication for Kisii youth and farmers...',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['dedicated_program'].queryset = Program.objects.filter(is_active=True).order_by('order', 'title')
        self.fields['dedicated_program'].required = False
        self.fields['dedicated_program'].empty_label = 'Where Need Is Greatest (General Fund)'

        config = PaymentIntegrationConfig.get_solo()
        active_choices = []
        if config.is_mpesa_active():
            active_choices.append((Donation.MPESA, 'M-Pesa (Safaricom)'))
        if config.is_paypal_active():
            active_choices.append((Donation.PAYPAL, 'PayPal'))
        if config.bank_enabled:
            active_choices.append((Donation.BANK, 'Direct Wire / Bank Transfer'))

        self.active_payment_choices = active_choices
        # Keep non-card active/configurable gateways valid for clean() diagnostics,
        # while rendering ONLY actually configured active providers in the HTML <select>.
        self.fields['payment_method'].choices = [
            (Donation.MPESA, 'M-Pesa (Safaricom)'),
            (Donation.PAYPAL, 'PayPal'),
            (Donation.BANK, 'Direct Wire / Bank Transfer'),
        ]
        self.fields['payment_method'].widget.choices = active_choices or [
            ('', 'No active payment channel configured'),
        ]

        if not self.initial.get('idempotency_key'):
            self.initial['idempotency_key'] = uuid.uuid4().hex

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('bot_honey'):
            raise forms.ValidationError('Bot trap triggered.')

        amt = cleaned_data.get('amount')
        if amt is not None and amt <= Decimal('0'):
            raise forms.ValidationError('Donation amount must be greater than zero.')

        config = PaymentIntegrationConfig.get_solo()
        method = cleaned_data.get('payment_method')
        currency = cleaned_data.get('currency')
        phone = cleaned_data.get('mpesa_phone', '')

        if method == Donation.MPESA:
            if not config.is_mpesa_active():
                raise forms.ValidationError(
                    'M-Pesa STK Push is not enabled yet. Please configure Daraja credentials in Dashboard -> Integrations or select an active payment channel.'
                )
            if currency != Donation.KES:
                raise forms.ValidationError('Safaricom M-Pesa STK Push only supports Kenyan Shillings (KES).')
            try:
                cleaned_data['mpesa_phone'] = normalize_kenyan_phone(phone)
            except ValueError as exc:
                self.add_error('mpesa_phone', str(exc))
            if amt is not None:
                try:
                    validate_mpesa_kes_amount(amt, min_kes=config.get_mpesa_min_amount())
                except ValueError as exc:
                    self.add_error('amount', str(exc))

        elif method == Donation.CARD:
            raise forms.ValidationError('Direct card payments are not currently available. Please choose M-Pesa, PayPal, or Direct Bank Transfer.')

        elif method == Donation.PAYPAL:
            if not config.is_paypal_active():
                raise forms.ValidationError('PayPal checkout is not currently available. Please select another active payment method.')
            if currency == Donation.KES:
                self.add_error('currency', 'PayPal does not support KES directly. Choose USD or EUR for PayPal, or use M-Pesa for KES.')
            if amt is not None and amt < Decimal('1.00'):
                self.add_error('amount', 'Minimum PayPal donation amount is 1.00.')

        elif method == Donation.BANK:
            if not config.bank_enabled:
                raise forms.ValidationError('Direct bank wire channel is currently disabled.')

        return cleaned_data


class TransparencyDocumentForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['doc_type'].required = True
        self.fields['doc_type'].max_length = 100

    def clean_doc_type(self):
        from core.models import TypedOption
        from core.taxonomy import normalize_typed_value
        return normalize_typed_value(
            TypedOption.SCOPE_DOCUMENT_CATEGORY,
            self.cleaned_data.get('doc_type'),
            field_label='Transparency Document Category',
            max_length=100,
            required=True,
        )

    class Meta:
        from core.models import TypedOption
        from core.widgets import TypedComboboxWidget
        model = TransparencyDocument
        fields = ['title', 'doc_type', 'fiscal_year', 'summary', 'published_date', 'file', 'is_active']
        widgets = {
            'title': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. 2024/2025 Audited Financial Statement',
            }),
            'doc_type': TypedComboboxWidget(
                scope=TypedOption.SCOPE_DOCUMENT_CATEGORY,
                placeholder='Choose a document category or type a new one...',
                attrs={
                    'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                    'maxlength': '100',
                },
            ),
            'fiscal_year': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. 2025 or 2024/25',
            }),
            'summary': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 3,
                'placeholder': 'Summary of audit findings, independent auditor name, and disclosures...',
            }),
            'published_date': forms.DateInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'type': 'date',
            }),
            'file': forms.FileInput(attrs={
                'class': 'w-full px-4 py-2 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-xs',
                'data-s3-purpose': 'transparency_doc',
            }),
        }

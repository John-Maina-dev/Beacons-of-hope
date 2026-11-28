from django import forms
from core.models import TypedOption
from core.taxonomy import normalize_typed_value
from core.widgets import TypedComboboxWidget
from .models import PartnerOrganization, PartnershipProposal


class PartnershipProposalForm(forms.ModelForm):
    # Honeypot field for spam prevention
    org_trap = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={'class': 'hidden', 'tabindex': '-1', 'autocomplete': 'off'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['support_type'].required = True
        self.fields['support_type'].max_length = 100

    def clean_support_type(self):
        return normalize_typed_value(
            TypedOption.SCOPE_PARTNERSHIP_SUPPORT,
            self.cleaned_data.get('support_type'),
            field_label='Support / Collaboration Type',
            max_length=100,
            required=True,
        )

    class Meta:
        model = PartnershipProposal
        fields = [
            'organization_name', 'contact_person', 'email', 'phone',
            'website', 'org_type', 'support_type', 'proposal_details',
        ]
        labels = {
            'support_type': 'Support / Collaboration Type',
        }
        help_texts = {
            'support_type': 'Choose an existing suggestion or type a custom way to collaborate.',
        }
        widgets = {
            'organization_name': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Organization / Company / Institution Name',
                'required': True,
            }),
            'contact_person': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Primary Contact Person (Name & Title)',
                'required': True,
            }),
            'email': forms.EmailInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'official.email@organization.org',
                'required': True,
            }),
            'phone': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': '+254 7XX XXX XXX / International phone',
            }),
            'website': forms.URLInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'https://www.yourorganization.org',
            }),
            'org_type': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'support_type': TypedComboboxWidget(
                scope=TypedOption.SCOPE_PARTNERSHIP_SUPPORT,
                placeholder='Pick a collaboration type or type your own...',
                attrs={
                    'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-semibold',
                    'maxlength': '100',
                },
            ),
            'proposal_details': forms.Textarea(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 4,
                'placeholder': 'Describe your proposed contribution (e.g. 20 refurbished Core i5 laptops, sponsor a cohort of 30 women farmers, joint research, seed grant)...',
                'required': True,
            }),
        }

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('org_trap'):
            raise forms.ValidationError('Automated submission rejected.')
        return cleaned_data


class PartnerOrganizationForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tier'].required = True
        self.fields['tier'].max_length = 100

    def clean_tier(self):
        return normalize_typed_value(
            TypedOption.SCOPE_PARTNER_TIER,
            self.cleaned_data.get('tier'),
            field_label='Partner Organization Tier / Type',
            max_length=100,
            required=True,
        )

    class Meta:
        model = PartnerOrganization
        fields = ['name', 'tier', 'website_url', 'description', 'logo', 'order', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Safaricom Foundation, Equity Group, Kisii County Govt',
            }),
            'tier': TypedComboboxWidget(
                scope=TypedOption.SCOPE_PARTNER_TIER,
                placeholder='Pick a partner tier or type a new one...',
                attrs={
                    'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                    'maxlength': '100',
                },
            ),
            'website_url': forms.URLInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'https://...',
            }),
            'description': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 3,
                'placeholder': 'Description of collaboration, grant support, or equipment provided...',
            }),
            'order': forms.NumberInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
        }


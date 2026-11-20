import os
from django import forms
from core.models import TypedOption
from core.sanitizer import sanitize_rich_text
from core.taxonomy import normalize_typed_value
from core.widgets import TypedComboboxWidget
from .models import VolunteerApplication, VolunteerOpportunity


class VolunteerApplicationForm(forms.ModelForm):
    # Anti-bot honeypot field
    bot_trap = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={'class': 'hidden', 'tabindex': '-1', 'autocomplete': 'off'}),
    )

    class Meta:
        model = VolunteerApplication
        fields = [
            'application_role', 'opportunity', 'full_name', 'email', 'phone', 'country_of_origin',
            'applicant_type', 'area_of_interest', 'skills_summary',
            'available_start_date', 'available_end_date', 'needs_accommodation',
            'cv_file',
        ]
        widgets = {
            'application_role': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-semibold',
            }),
            'opportunity': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'full_name': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Your Full Legal Name',
                'required': True,
            }),
            'email': forms.EmailInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'your.email@example.com',
                'required': True,
            }),
            'phone': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': '+254 7XX XXX XXX / International format',
                'required': True,
            }),
            'country_of_origin': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Kenya, United States, Germany, United Kingdom...',
                'required': True,
            }),
            'applicant_type': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'area_of_interest': TypedComboboxWidget(
                scope=TypedOption.SCOPE_OPPORTUNITY_CATEGORY,
                placeholder='Type an area or pick a suggestion...',
                attrs={
                    'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                    'maxlength': '100',
                },
            ),
            'skills_summary': forms.Textarea(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 4,
                'placeholder': 'Highlight your technical proficiencies, past volunteer missions, or university coursework...',
                'required': True,
            }),
            'available_start_date': forms.DateInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'type': 'date',
                'required': True,
            }),
            'available_end_date': forms.DateInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'type': 'date',
                'required': True,
            }),
            'cv_file': forms.FileInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-xs file:mr-4 file:py-2 file:px-4 file:rounded-lg file:border-0 file:text-xs file:font-semibold file:bg-brand-50 file:text-brand-700 dark:file:bg-brand-950 dark:file:text-brand-300',
                'accept': '.pdf,.doc,.docx',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['application_role'].required = False
        self.fields['application_role'].initial = VolunteerApplication.ROLE_VOLUNTEER
        self.fields['opportunity'].queryset = VolunteerOpportunity.objects.filter(is_active=True).order_by('order', 'title')
        self.fields['opportunity'].required = False
        self.fields['opportunity'].empty_label = 'General Open Volunteer Pool'
        self.fields['area_of_interest'].required = True
        self.fields['area_of_interest'].max_length = 100

    def clean_application_role(self):
        val = (self.cleaned_data.get('application_role') or '').strip().lower()
        if val in (
            VolunteerApplication.ROLE_VOLUNTEER,
            VolunteerApplication.ROLE_MENTOR,
            VolunteerApplication.ROLE_INTERN,
        ):
            return val
        return VolunteerApplication.ROLE_VOLUNTEER

    def clean_email(self):
        return (self.cleaned_data.get('email') or '').strip().lower()

    def clean_area_of_interest(self):
        return normalize_typed_value(
            TypedOption.SCOPE_OPPORTUNITY_CATEGORY,
            self.cleaned_data.get('area_of_interest'),
            field_label='Area of Interest / Category',
            max_length=100,
            required=True,
        )

    def clean_cv_file(self):
        cv = self.cleaned_data.get('cv_file')
        if cv:
            ext = os.path.splitext(cv.name)[1].lower()
            if ext not in ['.pdf', '.doc', '.docx']:
                raise forms.ValidationError('Only PDF and Word documents (.pdf, .doc, .docx) are allowed.')
            if cv.size > 10 * 1024 * 1024:
                raise forms.ValidationError('File size must be 10MB or less.')
        return cv

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('bot_trap'):
            raise forms.ValidationError('Automated request blocked.')
        start = cleaned_data.get('available_start_date')
        end = cleaned_data.get('available_end_date')
        if start and end and end < start:
            raise forms.ValidationError('Available end date cannot be earlier than start date.')
        if cleaned_data.get('applicant_type') == VolunteerApplication.TYPE_MENTOR:
            cleaned_data['application_role'] = VolunteerApplication.ROLE_MENTOR
        return cleaned_data


class VolunteerOpportunityForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance or not self.instance.pk:
            self.fields['is_active'].initial = True
            self.fields['order'].initial = 0
        self.fields['category'].required = True
        self.fields['category'].max_length = 100
        for opt_field in ('responsibilities', 'requirements', 'location', 'time_commitment', 'order'):
            if opt_field in self.fields:
                self.fields[opt_field].required = False

    def clean_category(self):
        return normalize_typed_value(
            TypedOption.SCOPE_OPPORTUNITY_CATEGORY,
            self.cleaned_data.get('category'),
            field_label='Opportunity Category / Type',
            max_length=100,
            required=True,
        )

    def clean_description(self):
        desc = sanitize_rich_text(self.cleaned_data.get('description', ''))
        if not desc or not desc.strip():
            raise forms.ValidationError('Please write a plain-English role description.')
        return desc

    def clean_responsibilities(self):
        return sanitize_rich_text(self.cleaned_data.get('responsibilities', ''))

    def clean_requirements(self):
        return sanitize_rich_text(self.cleaned_data.get('requirements', ''))

    def clean_location(self):
        return (self.cleaned_data.get('location') or '').strip() or 'Kisii County, Kenya (On-site or Hybrid)'

    def clean_time_commitment(self):
        return (self.cleaned_data.get('time_commitment') or '').strip() or '5-10 hours / week'

    def clean_order(self):
        val = self.cleaned_data.get('order')
        return val if val is not None else 0

    def clean(self):
        cleaned_data = super().clean()
        if self.data and '_publishing_controls_present' not in self.data:
            if not self.instance or not self.instance.pk:
                if 'is_active' not in self.data:
                    cleaned_data['is_active'] = True
                elif str(self.data.get('is_active')).lower() in ('false', '0', 'off', ''):
                    cleaned_data['is_active'] = False
        return cleaned_data

    class Meta:
        model = VolunteerOpportunity
        fields = [
            'title', 'category', 'description', 'responsibilities',
            'requirements', 'location', 'time_commitment', 'is_active', 'order',
        ]
        labels = {
            'title': 'Role Title',
            'category': 'Opportunity Category / Type',
            'description': 'Role Description',
            'responsibilities': 'Key Responsibilities (one per line)',
            'requirements': 'Requirements & Helpful Skills (one per line)',
            'location': 'Work Location / Mode',
            'time_commitment': 'Weekly Time Commitment',
            'is_active': 'Published — visible on public Opportunities page',
            'order': 'Display Order',
        }
        widgets = {
            'title': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Python & Web Development Mentor',
            }),
            'category': TypedComboboxWidget(
                scope=TypedOption.SCOPE_OPPORTUNITY_CATEGORY,
                placeholder='Type a category (e.g. Healthcare) or pick a suggestion...',
                attrs={
                    'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                    'maxlength': '100',
                },
            ),
            'description': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 3,
            }),
            'responsibilities': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-mono text-xs',
                'rows': 3,
                'placeholder': 'One responsibility per line...',
            }),
            'requirements': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-mono text-xs',
                'rows': 3,
                'placeholder': 'One requirement per line...',
            }),
            'location': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'time_commitment': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'w-5 h-5 rounded border-slate-300 text-emerald-600 focus:ring-emerald-500',
            }),
            'order': forms.NumberInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'min': '0',
            }),
        }


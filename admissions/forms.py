from django import forms
from django.db.models import Count, Q
from django.utils import timezone
from .models import Cohort, TraineeApplication
from programs.models import Program


def get_annotated_public_cohorts_queryset(program_id=None):
    """
    Build per-request queryset of visible website cohorts (excluding Draft/hidden),
    with Program preloaded and accepted student counts annotated in a single query.
    """
    qs = (
        Cohort.objects.select_related('program')
        .annotate(
            _accepted_count=Count(
                'applications',
                filter=Q(
                    applications__status=TraineeApplication.STATUS_ACCEPTED,
                    applications__is_deleted=False,
                ),
            )
        )
        .filter(is_active=True, program__is_active=True)
        .exclude(status=Cohort.STATUS_DRAFT)
        .order_by('-start_date', 'name')
    )
    if program_id:
        try:
            qs = qs.filter(program_id=int(program_id))
        except (TypeError, ValueError):
            pass
    return qs


class TraineeApplicationForm(forms.ModelForm):
    # Honeypot field for anti-spam bots
    company_site = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={'class': 'hidden', 'tabindex': '-1', 'autocomplete': 'off'}),
    )

    class Meta:
        model = TraineeApplication
        fields = [
            'full_name', 'email', 'phone_whatsapp', 'age', 'gender',
            'sub_county_ward', 'guardian_name_contact', 'program',
            'cohort', 'education_background', 'motivation_statement',
            'has_computer_access',
        ]
        widgets = {
            'full_name': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Your Full Official Name (as on ID / Birth Cert)',
                'required': True,
            }),
            'email': forms.EmailInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'email@example.com (optional, for decision letters)',
            }),
            'phone_whatsapp': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': '07XX XXX XXX / +254 7XX XXX XXX',
                'required': True,
            }),
            'age': forms.NumberInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. 19',
                'min': 15,
                'max': 35,
                'required': True,
            }),
            'gender': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'sub_county_ward': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Kitutu Chache South, Nyaribari Chache, Bonchari...',
                'required': True,
            }),
            'guardian_name_contact': forms.TextInput(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'Parent / Guardian / Next of Kin Name and Phone Number',
                'required': True,
            }),
            'program': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-semibold',
                'required': True,
            }),
            'cohort': forms.Select(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'education_background': forms.Textarea(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 3,
                'placeholder': 'e.g. Completed KCSE in 2024 at Nyanchwa High School; or Diploma in Agriculture...',
                'required': True,
            }),
            'motivation_statement': forms.Textarea(attrs={
                'class': 'w-full px-4 py-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 4,
                'placeholder': 'Explain why you are passionate about this track and how it will transform your family or community...',
                'required': True,
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['program'].queryset = Program.objects.filter(is_active=True).order_by('order', 'title')
        # Build fresh per-request queryset from DB; never cached at import/module load
        self.fields['cohort'].queryset = get_annotated_public_cohorts_queryset()
        self.fields['cohort'].label_from_instance = lambda obj: obj.public_option_label
        self.fields['cohort'].required = False
        self.fields['cohort'].empty_label = 'Earliest Available Open Cohort'

    def clean_cohort(self):
        cohort = self.cleaned_data.get('cohort')
        if cohort is not None:
            if not cohort.is_open_for_applications:
                if cohort.is_full:
                    raise forms.ValidationError(
                        f'"{cohort.name}" is currently Full ({cohort.accepted_count}/{cohort.capacity} seats filled). Please select an open cohort.'
                    )
                raise forms.ValidationError(
                    f'"{cohort.name}" is currently {cohort.public_status_label} and not accepting applications. Please select an open cohort.'
                )
        return cohort

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('company_site'):
            raise forms.ValidationError('Automated submission detected.')
        program = cleaned_data.get('program')
        cohort = cleaned_data.get('cohort')
        if program and cohort and cohort.program_id != program.id:
            self.add_error(
                'cohort',
                f'"{cohort.name}" belongs to "{cohort.program.title}". Please select a cohort for "{program.title}" or leave it on Earliest Available Open Cohort.',
            )
        return cleaned_data


class CohortForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['program'].queryset = Program.objects.all().order_by('order', 'title')
        if not self.instance or not self.instance.pk:
            self.fields['is_active'].initial = True
            self.fields['status'].initial = Cohort.STATUS_OPEN
            self.fields['capacity'].initial = 30
        self.fields['application_opens_date'].required = False
        self.fields['application_deadline'].required = False
        self.fields['status'].required = False
        self.fields['is_active'].required = False

    def clean_status(self):
        val = (self.cleaned_data.get('status') or '').strip()
        if not val:
            return Cohort.STATUS_OPEN
        return val

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        opens_date = cleaned_data.get('application_opens_date')
        closes_date = cleaned_data.get('application_deadline')

        if start_date and end_date and end_date < start_date:
            self.add_error('end_date', 'End date cannot be earlier than the start date.')
        if opens_date and closes_date and closes_date < opens_date:
            self.add_error('application_deadline', 'Application closing date cannot be earlier than the opening date.')

        # If submitted without explicit visibility controls marker (or when creating a new cohort),
        # default Show on website (is_active) to True unless explicitly unchecked.
        if self.data and '_cohort_visibility_controls_present' not in self.data:
            if not self.instance or not self.instance.pk:
                if 'is_active' not in self.data:
                    cleaned_data['is_active'] = True
                elif str(self.data.get('is_active')).lower() in ('false', '0', 'off', ''):
                    cleaned_data['is_active'] = False

        # When creating a new cohort with no status specified, default to Open when dates allow
        if not cleaned_data.get('status'):
            today = timezone.localdate()
            if closes_date and closes_date < today:
                cleaned_data['status'] = Cohort.STATUS_CLOSED
            else:
                cleaned_data['status'] = Cohort.STATUS_OPEN
        return cleaned_data

    class Meta:
        model = Cohort
        fields = [
            'program',
            'name',
            'status',
            'application_opens_date',
            'application_deadline',
            'capacity',
            'start_date',
            'end_date',
            'is_active',
        ]
        labels = {
            'program': 'Program Pathway',
            'name': 'Cohort Name',
            'status': 'Application Status',
            'application_opens_date': 'Application Opens Date',
            'application_deadline': 'Application Closes Date',
            'capacity': 'Seat Capacity',
            'start_date': 'Training Start Date',
            'end_date': 'Training End Date',
            'is_active': 'Show on website',
        }
        widgets = {
            'program': forms.Select(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'name': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Cohort 9 — Summer 2026',
            }),
            'start_date': forms.DateInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'type': 'date',
            }),
            'end_date': forms.DateInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'type': 'date',
            }),
            'capacity': forms.NumberInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'min': 1,
            }),
            'application_opens_date': forms.DateInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'type': 'date',
            }),
            'application_deadline': forms.DateInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'type': 'date',
            }),
            'status': forms.Select(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
            }),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'w-4 h-4 rounded border-slate-300 text-brand-600 focus:ring-brand-500 mt-0.5',
            }),
        }


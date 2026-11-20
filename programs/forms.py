from django import forms
from core.models import TypedOption
from core.sanitizer import sanitize_rich_text
from core.taxonomy import normalize_typed_value
from core.widgets import TypedComboboxWidget
from .models import Program


class ProgramForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Ensure sensible defaults for new programs
        if not self.instance or not self.instance.pk:
            self.fields['is_active'].initial = True
            self.fields['show_on_home'].initial = True
            self.fields['order'].initial = 0
        self.fields['track'].required = True
        self.fields['track'].max_length = 100
        # Make optional text/schedule fields non-blocking with sensible defaults
        for opt_field in (
            'tagline', 'curriculum_pathways', 'objectives', 'outcomes_achieved',
            'location', 'duration', 'placement_rate', 'tuition_status',
            'cover_image', 'icon_name', 'badge_color', 'order',
        ):
            if opt_field in self.fields:
                self.fields[opt_field].required = False

    def clean_track(self):
        return normalize_typed_value(
            TypedOption.SCOPE_PROGRAM_TRACK,
            self.cleaned_data.get('track'),
            field_label='Program Track / Category',
            max_length=100,
            required=True,
        )

    def clean_summary(self):
        return sanitize_rich_text(self.cleaned_data.get('summary', ''))

    def clean_order(self):
        val = self.cleaned_data.get('order')
        return val if val is not None else 0

    def clean_icon_name(self):
        return (self.cleaned_data.get('icon_name') or '').strip() or 'laptop'

    def clean_badge_color(self):
        return (self.cleaned_data.get('badge_color') or '').strip() or 'brand'

    def clean_location(self):
        return (self.cleaned_data.get('location') or '').strip() or 'Kisii Innovation Center, Kenya'

    def clean_duration(self):
        return (self.cleaned_data.get('duration') or '').strip() or '12 Weeks Intensive'

    def clean_placement_rate(self):
        return (self.cleaned_data.get('placement_rate') or '').strip() or '78% Employed / Enterprise'

    def clean_tuition_status(self):
        return (self.cleaned_data.get('tuition_status') or '').strip() or '100% Subsidized'

    def clean(self):
        cleaned_data = super().clean()
        # If submitted without the browser form marker (e.g. API/test POST that omits checkboxes),
        # preserve default True for new programs unless explicitly passed as falsy.
        if self.data and '_publishing_controls_present' not in self.data:
            if not self.instance or not self.instance.pk:
                if 'is_active' not in self.data:
                    cleaned_data['is_active'] = True
                elif str(self.data.get('is_active')).lower() in ('false', '0', 'off', ''):
                    cleaned_data['is_active'] = False
                if 'show_on_home' not in self.data:
                    cleaned_data['show_on_home'] = True
                elif str(self.data.get('show_on_home')).lower() in ('false', '0', 'off', ''):
                    cleaned_data['show_on_home'] = False
        return cleaned_data

    class Meta:
        model = Program
        fields = [
            'title', 'track', 'tagline', 'summary',
            'curriculum_pathways', 'objectives', 'outcomes_achieved',
            'location', 'duration', 'placement_rate', 'tuition_status',
            'cover_image', 'icon_name', 'badge_color',
            'is_active', 'show_on_home', 'order',
        ]
        labels = {
            'title': 'Program Title',
            'track': 'Program Track / Category',
            'tagline': 'Short Tagline (One-Line Summary)',
            'summary': 'Program Overview & Description',
            'curriculum_pathways': 'Step-by-Step Curriculum Modules',
            'objectives': 'Key Learning Objectives',
            'outcomes_achieved': 'Graduate Outcomes & Impact Milestones',
            'location': 'Training Location / Campus',
            'duration': 'Schedule & Duration',
            'placement_rate': 'Graduate Placement / Success Metric',
            'tuition_status': 'Tuition & Scholarship Status',
            'cover_image': 'Program Cover Photo',
            'icon_name': 'Display Icon',
            'badge_color': 'Accent Color Theme',
            'is_active': 'Published — visible on website',
            'show_on_home': 'Show on home page',
            'order': 'Display Order',
        }
        widgets = {
            'title': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Youth Digital Skills & Software Apprenticeship',
            }),
            'track': TypedComboboxWidget(
                scope=TypedOption.SCOPE_PROGRAM_TRACK,
                placeholder='Type a track (e.g. Digital Skills) or pick a suggestion...',
                attrs={
                    'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                    'maxlength': '100',
                },
            ),
            'tagline': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Master Web Development, Python & Remote Freelancing in 12 Weeks',
            }),
            'summary': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'rows': 4,
                'placeholder': 'Detailed overview of the program, who can apply, and what students learn...',
            }),
            'curriculum_pathways': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-mono text-xs',
                'rows': 4,
                'placeholder': 'One module per line, e.g.:\nWeek 1-2: Computer Literacy & Problem Solving\nWeek 3-6: Web Technologies (HTML, CSS, JS)\nWeek 7-10: Backend Development with Python & Django\nWeek 11-12: Capstone Projects & Mentorship',
            }),
            'objectives': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-mono text-xs',
                'rows': 4,
                'placeholder': 'One learning objective per line, e.g.:\nBridge the digital divide for rural Kisii youth\nProvide access to modern laptop workstations\nGraduate industry-ready developers with real portfolios',
            }),
            'outcomes_achieved': forms.Textarea(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500 font-mono text-xs',
                'rows': 4,
                'placeholder': 'One outcome per line, e.g.:\n82% remote work and local tech internship placement\nAverage trainee post-program income increases by 3.5x',
            }),
            'location': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. Kisii Innovation Hub & Kitutu Chache Field Center',
            }),
            'duration': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. 12 Weeks Intensive (Mon–Fri, 9am–4pm)',
            }),
            'placement_rate': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. 78% Employed / Enterprise',
            }),
            'tuition_status': forms.TextInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'placeholder': 'e.g. 100% Subsidized (Donor Funded)',
            }),
            'cover_image': forms.ClearableFileInput(attrs={
                'class': 'w-full text-xs text-slate-600 dark:text-slate-300 file:mr-3 file:py-2 file:px-4 file:rounded-xl file:border-0 file:text-xs file:font-bold file:bg-brand-50 file:text-brand-700 dark:file:bg-brand-950/60 dark:file:text-brand-300 hover:file:bg-brand-100',
                'accept': 'image/*',
            }),
            'icon_name': forms.Select(
                choices=[
                    ('laptop', 'Laptop / Digital Skills'),
                    ('sprout', 'Sprout / Smart Agriculture'),
                    ('briefcase', 'Briefcase / Entrepreneurship'),
                    ('cpu', 'CPU / Hardware & IoT'),
                    ('book-open', 'Book / Education & Literacy'),
                    ('globe', 'Globe / Remote Work & Trade'),
                    ('sun', 'Sun / Clean Energy & Solar'),
                    ('award', 'Award / Vocational Certification'),
                ],
                attrs={
                    'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                },
            ),
            'badge_color': forms.Select(
                choices=[
                    ('brand', 'Brand Blue / Sky'),
                    ('hope', 'Hope Warm Amber / Gold'),
                    ('emerald', 'Emerald Green'),
                    ('purple', 'Royal Purple'),
                ],
                attrs={
                    'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                },
            ),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'w-5 h-5 rounded border-slate-300 text-emerald-600 focus:ring-emerald-500',
            }),
            'show_on_home': forms.CheckboxInput(attrs={
                'class': 'w-5 h-5 rounded border-slate-300 text-brand-600 focus:ring-brand-500',
            }),
            'order': forms.NumberInput(attrs={
                'class': 'w-full px-4 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
                'min': '0',
            }),
        }


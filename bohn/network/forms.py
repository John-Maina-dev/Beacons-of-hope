import re
from datetime import date

from django import forms
from django.contrib.auth.models import User

from .models import (
    ContactMessage,
    Donation,
    HeroSlide,
    NewsletterSubscriber,
    PartnershipInquiry,
    Program,
    SessionMedia,
    SiteSettings,
    SystemNotification,
    TraineeApplication,
    UserProfile,
    VolunteerApplication,
)

INPUT_CLASSES = (
    'block w-full rounded-xl border border-slate-300 bg-white px-4 py-3 text-base text-slate-800 '
    'placeholder-slate-400 shadow-sm focus:border-emerald-600 focus:outline-none '
    'focus:ring-2 focus:ring-emerald-200'
)
FILE_CLASSES = (
    'block w-full text-sm text-slate-600 file:mr-4 file:rounded-full file:border-0 '
    'file:bg-emerald-50 file:px-4 file:py-2 file:font-semibold file:text-emerald-800 '
    'hover:file:bg-emerald-100'
)
CHECKBOX_CLASSES = 'h-5 w-5 rounded border-slate-300 text-emerald-700 focus:ring-emerald-600'

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
CV_EXTENSIONS = ('.pdf', '.doc', '.docx')


class TailwindFormMixin:
    """Apply the BoHN Tailwind styling to every widget and add a spam honeypot."""

    honeypot = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs['class'] = CHECKBOX_CLASSES
            elif isinstance(widget, forms.ClearableFileInput):
                widget.attrs['class'] = FILE_CLASSES
            else:
                widget.attrs['class'] = INPUT_CLASSES
        if self.honeypot:
            self.fields['website'] = forms.CharField(
                required=False,
                widget=forms.TextInput(attrs={'tabindex': '-1', 'autocomplete': 'off'}),
            )

    def clean_website(self):
        if self.cleaned_data.get('website'):
            raise forms.ValidationError('Spam detected.')
        return ''


def normalise_kenyan_phone(raw):
    """Return a phone number as 2547XXXXXXXX / 2541XXXXXXXX or raise ValueError."""
    digits = re.sub(r'[\s\-\(\)\+]', '', raw or '')
    if digits.startswith('0') and len(digits) == 10:
        digits = '254' + digits[1:]
    elif digits.startswith('254') and len(digits) == 12:
        pass
    elif len(digits) == 9 and digits[0] in '71':
        digits = '254' + digits
    else:
        raise ValueError('Invalid number')
    if digits[3] not in '71':
        raise ValueError('Invalid number')
    return digits


class TraineeApplicationForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = TraineeApplication
        fields = [
            'full_name', 'email', 'phone_whatsapp', 'age', 'gender', 'sub_county_ward',
            'guardian_name_contact', 'program', 'education_background', 'motivation_statement',
        ]
        widgets = {
            'education_background': forms.Textarea(attrs={
                'rows': 3,
                'placeholder': 'For example: KCSE 2023, Form 4 completed, Grade C+',
            }),
            'motivation_statement': forms.Textarea(attrs={
                'rows': 5,
                'placeholder': 'Tell us why you want to join and what you hope to do after the programme.',
            }),
            'phone_whatsapp': forms.TextInput(attrs={'placeholder': '07XX XXX XXX', 'inputmode': 'tel'}),
            'sub_county_ward': forms.TextInput(attrs={'placeholder': 'For example: Nyaribari Chache / Keumbu Ward'}),
            'guardian_name_contact': forms.TextInput(attrs={'placeholder': 'Name and phone number'}),
            'age': forms.NumberInput(attrs={'min': 14, 'max': 35, 'inputmode': 'numeric'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['program'].queryset = Program.objects.filter(is_active=True)
        self.fields['program'].empty_label = 'Choose a programme'
        self.fields['email'].required = False
        self.fields['email'].label = 'Email (optional)'
        self.fields['gender'].choices = [('', 'Select')] + list(TraineeApplication.GENDERS)

    def clean_age(self):
        age = self.cleaned_data['age']
        if age < 14 or age > 35:
            raise forms.ValidationError('Our programmes are open to young people aged 14 to 35.')
        return age

    def clean_phone_whatsapp(self):
        value = self.cleaned_data['phone_whatsapp']
        try:
            return normalise_kenyan_phone(value)
        except ValueError:
            raise forms.ValidationError('Enter a valid Kenyan phone number, for example 0712 345 678.')


class VolunteerApplicationForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = VolunteerApplication
        fields = [
            'full_name', 'email', 'phone', 'country_of_origin', 'applicant_type',
            'area_of_interest', 'skills_summary', 'available_start_date',
            'available_end_date', 'needs_accommodation', 'cv_file',
        ]
        widgets = {
            'available_start_date': forms.DateInput(attrs={'type': 'date'}),
            'available_end_date': forms.DateInput(attrs={'type': 'date'}),
            'skills_summary': forms.Textarea(attrs={
                'rows': 4,
                'placeholder': 'Tell us about your skills, studies or work experience.',
            }),
            'phone': forms.TextInput(attrs={'placeholder': '+254 7XX XXX XXX or international number', 'inputmode': 'tel'}),
        }
        labels = {
            'needs_accommodation': 'I need help arranging accommodation in Kisii',
            'cv_file': 'CV / Resume (PDF or Word, max 5 MB)',
            'available_start_date': 'Available from',
            'available_end_date': 'Available until',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['applicant_type'].choices = [('', 'Select')] + list(VolunteerApplication.APPLICANT_TYPES)
        self.fields['area_of_interest'].choices = [('', 'Select')] + list(VolunteerApplication.INTERESTS)

    def clean_cv_file(self):
        cv = self.cleaned_data.get('cv_file')
        if cv and hasattr(cv, 'size'):
            if cv.size > MAX_UPLOAD_BYTES:
                raise forms.ValidationError('Please upload a file smaller than 5 MB.')
            if not cv.name.lower().endswith(CV_EXTENSIONS):
                raise forms.ValidationError('Please upload a PDF or Word document.')
        return cv

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get('available_start_date')
        end = cleaned.get('available_end_date')
        if start and start < date.today():
            self.add_error('available_start_date', 'The start date cannot be in the past.')
        if start and end and end < start:
            self.add_error('available_end_date', 'The end date must be after the start date.')
        return cleaned


class PartnershipInquiryForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = PartnershipInquiry
        fields = [
            'organization_name', 'contact_person', 'email', 'phone', 'org_type',
            'support_type', 'equipment_or_proposal_details',
        ]
        widgets = {
            'equipment_or_proposal_details': forms.Textarea(attrs={
                'rows': 5,
                'placeholder': 'Describe the equipment you can donate (for example 10 laptops) or your proposal.',
            }),
        }
        labels = {
            'org_type': 'Type of organisation',
            'support_type': 'How would you like to support us?',
            'equipment_or_proposal_details': 'Equipment or proposal details',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['org_type'].choices = [('', 'Select')] + list(PartnershipInquiry.ORG_TYPES)
        self.fields['support_type'].choices = [('', 'Select')] + list(PartnershipInquiry.SUPPORT_TYPES)


class ContactForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = ContactMessage
        fields = ['name', 'email', 'subject', 'message']
        widgets = {'message': forms.Textarea(attrs={'rows': 5})}


class NewsletterForm(forms.ModelForm):
    class Meta:
        model = NewsletterSubscriber
        fields = ['email']

    def validate_unique(self):
        # Re-subscribing an existing address is handled gracefully in the view.
        pass


MIN_DONATION = {'KES': 100, 'USD': 1, 'EUR': 1, 'GBP': 1}


class DonationForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = Donation
        fields = [
            'donor_name', 'donor_email', 'donor_country', 'amount', 'currency', 'frequency',
            'payment_method', 'mpesa_phone_number', 'dedicated_project',
        ]
        widgets = {
            'amount': forms.NumberInput(attrs={'min': 1, 'step': '1', 'inputmode': 'decimal'}),
            'mpesa_phone_number': forms.TextInput(attrs={'placeholder': '07XX XXX XXX', 'inputmode': 'tel'}),
        }
        labels = {
            'donor_name': 'Full name',
            'donor_email': 'Email (your receipt is shown on screen and kept on record)',
            'donor_country': 'Country',
            'mpesa_phone_number': 'M-Pesa phone number',
            'dedicated_project': 'Dedicate my gift to',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['dedicated_project'].queryset = Program.objects.filter(is_active=True)
        self.fields['dedicated_project'].empty_label = 'Where it is needed most'
        self.fields['dedicated_project'].required = False
        self.fields['mpesa_phone_number'].required = False

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount <= 0:
            raise forms.ValidationError('Please enter an amount greater than zero.')
        return amount

    def clean(self):
        cleaned = super().clean()
        amount = cleaned.get('amount')
        currency = cleaned.get('currency')
        method = cleaned.get('payment_method')
        if amount is not None and currency and amount < MIN_DONATION.get(currency, 1):
            self.add_error('amount', f'The minimum gift is {currency} {MIN_DONATION[currency]}.')
        if method == Donation.MPESA:
            phone = cleaned.get('mpesa_phone_number', '')
            try:
                cleaned['mpesa_phone_number'] = normalise_kenyan_phone(phone)
            except ValueError:
                self.add_error('mpesa_phone_number', 'Enter the Safaricom number to prompt, for example 0712 345 678.')
            if currency and currency != Donation.KES:
                self.add_error('currency', 'M-Pesa payments are made in Kenyan shillings (KES).')
        else:
            cleaned['mpesa_phone_number'] = ''
        return cleaned


class UserRegisterForm(TailwindFormMixin, forms.Form):
    first_name = forms.CharField(max_length=100, label='First Name')
    last_name = forms.CharField(max_length=100, label='Last Name')
    username = forms.CharField(max_length=100, label='Username')
    email = forms.EmailField(label='Email Address')
    phone_whatsapp = forms.CharField(max_length=25, label='Phone / WhatsApp Number')
    role = forms.ChoiceField(
        choices=[
            ('trainee', 'Trainee (Youth Digital Skills / Agriculture)'),
            ('volunteer', 'Volunteer / University Intern'),
            ('partner', 'Partner / Community Leader'),
            ('donor', 'Supporter / Donor'),
        ],
        label='I am joining as a',
    )
    sub_county_ward = forms.CharField(max_length=150, label='Sub-County / Ward in Kisii', required=False)
    bio = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), label='Brief Bio or Background', required=False)
    password = forms.CharField(widget=forms.PasswordInput(), label='Password')
    confirm_password = forms.CharField(widget=forms.PasswordInput(), label='Confirm Password')

    def clean_username(self):
        username = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('This username is already taken.')
        return username

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this email address already exists.')
        return email

    def clean_phone_whatsapp(self):
        val = self.cleaned_data.get('phone_whatsapp', '')
        try:
            return normalise_kenyan_phone(val)
        except Exception:
            return val

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get('password')
        p2 = cleaned.get('confirm_password')
        if p1 and p2 and p1 != p2:
            self.add_error('confirm_password', 'Passwords do not match.')
        return cleaned


class UserLoginForm(forms.Form):
    username_or_email = forms.CharField(
        label='Username or Email',
        widget=forms.TextInput(attrs={'class': INPUT_CLASSES, 'placeholder': 'username or email@example.com'}),
    )
    password = forms.CharField(
        label='Password',
        widget=forms.PasswordInput(attrs={'class': INPUT_CLASSES, 'placeholder': '••••••••'}),
    )


class UserProfileForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ['phone_whatsapp', 'sub_county_ward', 'bio', 'avatar']
        widgets = {
            'bio': forms.Textarea(attrs={'rows': 3}),
        }


class HeroSlideForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = HeroSlide
        fields = [
            'title', 'subtitle', 'badge_text', 'background_image', 'background_image_url',
            'video_background_url', 'primary_button_text', 'primary_button_url',
            'secondary_button_text', 'secondary_button_url', 'display_order', 'is_active',
        ]
        widgets = {
            'subtitle': forms.Textarea(attrs={'rows': 2}),
        }


class SessionMediaForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = SessionMedia
        fields = [
            'title', 'caption', 'media_type', 'program', 'image_file', 'image_url',
            'video_file', 'external_video_url', 'session_date', 'location', 'is_featured_on_home',
        ]
        widgets = {
            'caption': forms.Textarea(attrs={'rows': 3}),
            'session_date': forms.DateInput(attrs={'type': 'date'}),
        }


class SiteSettingsForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = [
            'site_name', 'tagline', 'mission_statement', 'contact_email', 'contact_phone',
            'whatsapp_number', 'office_address', 'show_impact_counter', 'show_urgent_appeal_banner',
            'urgent_appeal_text', 'facebook_url', 'twitter_url', 'instagram_url', 'youtube_url',
        ]
        widgets = {
            'mission_statement': forms.Textarea(attrs={'rows': 3}),
            'urgent_appeal_text': forms.Textarea(attrs={'rows': 2}),
        }


class SmtpSettingsForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = [
            'smtp_host', 'smtp_port', 'smtp_use_tls', 'smtp_use_ssl', 'smtp_username',
            'smtp_password', 'default_from_email',
        ]
        widgets = {
            'smtp_password': forms.PasswordInput(render_value=True),
        }


class BroadcastEmailForm(forms.Form):
    AUDIENCE_CHOICES = [
        ('all_users', 'All Registered Users'),
        ('trainees', 'All Approved Trainees'),
        ('volunteers', 'All Volunteers & Interns'),
        ('donors', 'All Donors'),
        ('subscribers', 'All Newsletter Subscribers'),
        ('single', 'Specific Email Address'),
    ]

    audience = forms.ChoiceField(
        choices=AUDIENCE_CHOICES,
        widget=forms.Select(attrs={'class': INPUT_CLASSES, 'x-model': 'audience'}),
    )
    single_email = forms.EmailField(
        required=False,
        label='Recipient Email (if specific email selected)',
        widget=forms.EmailInput(attrs={'class': INPUT_CLASSES, 'placeholder': 'name@example.com'}),
    )
    subject = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={'class': INPUT_CLASSES, 'placeholder': 'Broadcast Subject / Announcement'}),
    )
    message = forms.CharField(
        widget=forms.Textarea(attrs={
            'class': INPUT_CLASSES, 'rows': 6,
            'placeholder': 'Write your update, newsletter, or announcement here (HTML or plain text supported)...'
        }),
    )
    cta_text = forms.CharField(
        required=False,
        label='Call to Action Button Text (optional)',
        widget=forms.TextInput(attrs={'class': INPUT_CLASSES, 'placeholder': 'e.g. View Portal, Read Update'}),
    )
    cta_url = forms.URLField(
        required=False,
        label='Call to Action URL (optional)',
        widget=forms.URLInput(attrs={'class': INPUT_CLASSES, 'placeholder': 'https://...'}),
    )
    push_system_notification = forms.BooleanField(
        required=False,
        initial=True,
        label='Also create an in-app system notification for registered users',
        widget=forms.CheckboxInput(attrs={'class': CHECKBOX_CLASSES}),
    )


from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password

from .models import Profile

FIELD_CLASSES = (
    'w-full px-4 py-3 rounded-2xl bg-slate-50 dark:bg-slate-800/80 '
    'border border-slate-200 dark:border-slate-700 text-slate-900 dark:text-white '
    'text-sm focus:outline-none focus:ring-2 focus:ring-brand-500 transition-colors'
)


class RegistrationForm(forms.Form):
    PUBLIC_REGISTRATION_CHOICES = [
        (Profile.TYPE_SUPPORTER, 'User / Supporter'),
        (Profile.TYPE_STUDENT, 'Student / Trainee'),
        (Profile.TYPE_VOLUNTEER, 'Volunteer'),
        (Profile.TYPE_MENTOR, 'Mentor'),
        (Profile.TYPE_DONOR, 'Donor / Supporter'),
        (Profile.TYPE_PARTNER, 'Partner (Community / NGO)'),
    ]
    ALLOWED_PUBLIC_TYPES = frozenset(code for code, _ in PUBLIC_REGISTRATION_CHOICES)
    FORBIDDEN_PRIVILEGE_VALUES = frozenset({'admin', 'super_admin', 'superadmin', 'superuser', 'staff', 'root'})

    username = forms.CharField(max_length=150)
    email = forms.EmailField()
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    phone = forms.CharField(max_length=30, required=False)
    user_type = forms.ChoiceField(
        choices=PUBLIC_REGISTRATION_CHOICES,
        initial=Profile.TYPE_SUPPORTER,
        required=False,
    )
    interest = forms.CharField(max_length=60, required=False)
    password = forms.CharField(widget=forms.PasswordInput)
    password_confirm = forms.CharField(widget=forms.PasswordInput)

    def clean_username(self):
        username = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(f"Username '{username}' is already taken.")
        return username

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(f"An account with email '{email}' already exists.")
        return email

    def clean_user_type(self):
        val = (self.cleaned_data.get('user_type') or '').strip().lower()
        if not val:
            return Profile.TYPE_SUPPORTER
        if val in self.FORBIDDEN_PRIVILEGE_VALUES:
            raise forms.ValidationError("Privileged roles (Admin / Super Admin) cannot be selected on public registration.")
        if val not in self.ALLOWED_PUBLIC_TYPES:
            raise forms.ValidationError("Please choose a valid community account type.")
        return val

    def clean_interest(self):
        val = (self.cleaned_data.get('interest') or '').strip()
        if val.lower() in self.FORBIDDEN_PRIVILEGE_VALUES:
            raise forms.ValidationError("Privileged roles cannot be requested during self-registration.")
        return val

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get('password')
        password_confirm = cleaned.get('password_confirm')
        if password and password_confirm and password != password_confirm:
            self.add_error('password_confirm', "Passwords do not match.")
        if password:
            validate_password(password)
        return cleaned


class VolunteerInviteSignupForm(forms.Form):
    """
    Password & profile completion form for a Volunteer or Mentor following a
    single-use 7-day invitation token link. Name and email are locked from the application.
    """
    username = forms.CharField(max_length=150, required=False)
    phone = forms.CharField(max_length=30, required=False)
    password = forms.CharField(widget=forms.PasswordInput)
    password_confirm = forms.CharField(widget=forms.PasswordInput)

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()
        if username and User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(f"Username '{username}' is already taken. Please choose another.")
        return username

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get('password')
        password_confirm = cleaned.get('password_confirm')
        if password and password_confirm and password != password_confirm:
            self.add_error('password_confirm', 'Passwords do not match.')
        if password:
            validate_password(password)
        return cleaned


class UserProfileUpdateForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=True)
    email = forms.EmailField(required=True)

    class Meta:
        model = Profile
        fields = ['phone', 'interest', 'photo']

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user_instance = user
        if user:
            self.fields['first_name'].initial = user.first_name
            self.fields['last_name'].initial = user.last_name
            self.fields['email'].initial = user.email
        for name, field in self.fields.items():
            if name == 'photo':
                field.widget.attrs['class'] = (
                    'block w-full text-xs text-slate-600 dark:text-slate-300 '
                    'file:mr-4 file:rounded-xl file:border-0 file:bg-brand-50 dark:file:bg-brand-950 '
                    'file:px-4 file:py-2 file:font-semibold file:text-brand-700 dark:file:text-brand-300'
                )
            else:
                field.widget.attrs['class'] = FIELD_CLASSES


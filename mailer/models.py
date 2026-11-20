import base64
import hashlib
import smtplib
import socket
import ssl
from cryptography.fernet import Fernet

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail.backends.smtp import EmailBackend
from django.db import models


def _get_fernet():
    """Derive a safe, consistent Fernet key for encrypting SMTP credentials."""
    raw_key = (
        getattr(settings, 'EMAIL_ENCRYPTION_KEY', None)
        or getattr(settings, 'FIELD_ENCRYPTION_KEY', None)
    )
    if not raw_key:
        derived = hashlib.sha256(settings.SECRET_KEY.encode('utf-8')).digest()
        raw_key = base64.urlsafe_b64encode(derived)
    elif isinstance(raw_key, str):
        raw_key = raw_key.encode('utf-8')
    return Fernet(raw_key)


def encrypt_secret(plain_text: str) -> str:
    if not plain_text:
        return ""
    try:
        f = _get_fernet()
        return f.encrypt(plain_text.encode('utf-8')).decode('utf-8')
    except Exception:
        return plain_text


def decrypt_secret(cipher_text: str) -> str:
    if not cipher_text:
        return ""
    try:
        f = _get_fernet()
        return f.decrypt(cipher_text.encode('utf-8')).decode('utf-8')
    except Exception:
        # Fallback if plaintext or unencrypted
        return cipher_text


class EmailConfiguration(models.Model):
    """
    Singleton SMTP and gateway configuration editable from the dashboard.
    Dynamically read at email dispatch time without requiring a server reboot.
    """

    host = models.CharField(max_length=255, default='smtp.gmail.com', help_text='SMTP Server Host (e.g. smtp.gmail.com, smtp.office365.com)')
    port = models.PositiveIntegerField(default=587, null=True, blank=True, help_text='Common: 587 (TLS), 465 (SSL), 25')
    username = models.CharField(max_length=254, blank=True, help_text='SMTP account username or full email address')
    password_encrypted = models.TextField(blank=True, help_text='Fernet encrypted SMTP credentials')

    use_tls = models.BooleanField(default=True, help_text='Use STARTTLS (standard for port 587)')
    use_ssl = models.BooleanField(default=False, help_text='Use implicit SSL/TLS (standard for port 465)')
    timeout = models.PositiveIntegerField(default=10, help_text='Connection timeout in seconds')

    from_name = models.CharField(max_length=150, default='Beacons of Hope', help_text='Display name shown to recipients')
    from_email = models.EmailField(default='noreply@beaconsofhope.org', help_text='Sender address')
    reply_to = models.EmailField(blank=True, default='contact@beaconsofhope.org', help_text='Inquiry reply-to address')

    is_active = models.BooleanField(default=True, help_text='Enable custom database SMTP engine; uncheck to fall back to environment defaults')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Email Configuration'
        verbose_name_plural = 'Email Configuration'

    def __str__(self):
        return f'SMTP Configuration ({self.host}:{self.port})'

    @classmethod
    def get_solo(cls):
        obj = cls.objects.first()
        if not obj:
            obj = cls.objects.create()
        return obj

    def set_password(self, plain_text_pw: str):
        if plain_text_pw:
            self.password_encrypted = encrypt_secret(plain_text_pw)

    @property
    def decrypted_password(self) -> str:
        return decrypt_secret(self.password_encrypted)

    @property
    def masked_password(self) -> str:
        if not self.password_encrypted:
            return ""
        return "••••••••••••"

    @property
    def formatted_from_header(self) -> str:
        if self.from_name:
            return f"{self.from_name} <{self.from_email}>"
        return self.from_email

    def test_smtp_connection(self, recipient_email: str) -> tuple[bool, str]:
        """
        Conducts an interactive diagnostic test of the configured SMTP gateway.
        Returns (success: bool, diagnostic_message: str).
        """
        if not self.host or not self.port:
            return False, "SMTP Host and Port must be configured before testing."

        password = self.decrypted_password

        try:
            # 1. Socket resolution test
            try:
                socket.create_connection((self.host, self.port), timeout=self.timeout)
            except socket.gaierror:
                return False, f"DNS error: Unable to resolve SMTP host '{self.host}'. Check for typos."
            except (socket.timeout, OSError) as e:
                return False, f"Network timeout connecting to {self.host}:{self.port}. Verify port and firewall ({str(e)})."

            # 2. SMTP Protocol Handshake
            backend = EmailBackend(
                host=self.host,
                port=self.port,
                username=self.username,
                password=password,
                use_tls=self.use_tls,
                use_ssl=self.use_ssl,
                timeout=self.timeout,
                fail_silently=False,
            )

            backend.open()

            # 3. Send test message
            from django.core.mail import EmailMessage
            test_msg = EmailMessage(
                subject="Beacons of Hope — SMTP Gateway Connection Verified",
                body=(
                    f"Hello,\n\n"
                    f"This test email confirms that your custom SMTP gateway configuration for "
                    f"'{self.from_name}' is active, authenticated, and functioning properly.\n\n"
                    f"Gateway Host: {self.host}:{self.port}\n"
                    f"Security: {'STARTTLS' if self.use_tls else ('SSL' if self.use_ssl else 'Plaintext')}\n"
                    f"Sender: {self.formatted_from_header}\n\n"
                    f"— Beacons of Hope Platform Team"
                ),
                from_email=self.formatted_from_header,
                to=[recipient_email],
                reply_to=[self.reply_to] if self.reply_to else None,
                connection=backend,
            )
            test_msg.send(fail_silently=False)
            backend.close()

            return True, f"Connection successfully verified! A test email has been delivered to {recipient_email}."

        except smtplib.SMTPAuthenticationError as e:
            msg = f"Authentication failed for user '{self.username}'."
            if "gmail.com" in self.host.lower():
                msg += " (Google requires a 16-character App Password when 2-Step Verification is enabled)."
            elif "office365.com" in self.host.lower() or "outlook.com" in self.host.lower():
                msg += " (Microsoft 365 may require an App Password or SMTP AUTH enabled in tenant admin)."
            return False, msg

        except ssl.SSLError as e:
            return False, f"SSL/TLS Handshake error: {str(e)}. Check if TLS is enabled on SSL port 465 or vice versa."

        except Exception as e:
            return False, f"SMTP Connection error: {str(e)}"


class EmailTemplate(models.Model):
    """Reusable email templates editable from the admin dashboard."""

    template_key = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=150)
    subject = models.CharField(max_length=250)
    body_html = models.TextField()
    body_text = models.TextField(blank=True)
    variables_help = models.TextField(
        blank=True,
        default='{{ name }}, {{ reset_link }}, {{ site_name }}, {{ portal_url }}',
        help_text='Placeholders accessible in subject and body',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.template_key})'

    def render_content(self, context: dict) -> tuple[str, str, str]:
        """Interpolates variables like {{ name }}, {{ site_name }} in subject and bodies."""
        subject = self.subject
        html_body = self.body_html
        text_body = self.body_text or ""

        for key, val in context.items():
            placeholder = f"{{{{ {key} }}}}"
            placeholder_no_space = f"{{{{{key}}}}}"
            val_str = str(val or "")
            subject = subject.replace(placeholder, val_str).replace(placeholder_no_space, val_str)
            html_body = html_body.replace(placeholder, val_str).replace(placeholder_no_space, val_str)
            text_body = text_body.replace(placeholder, val_str).replace(placeholder_no_space, val_str)

        return subject, html_body, text_body

    @classmethod
    def seed_default_templates(cls):
        """Seeds all 8 default email templates if they do not yet exist."""
        defaults = [
            {
                'template_key': 'welcome',
                'name': 'Welcome to Beacons of Hope',
                'subject': 'Welcome to Beacons of Hope, {{ name }}!',
                'body_html': '<p>Hello {{ name }},</p><p>Welcome to Beacons of Hope! Your account is active and you are now part of our community of change-makers.</p><p>Explore our programs and community stories anytime at {{ site_name }}.</p>',
                'body_text': 'Hello {{ name }},\n\nWelcome to Beacons of Hope! Your account is active.',
            },
            {
                'template_key': 'pending_approval',
                'name': 'Registration Awaiting Approval',
                'subject': 'Registration Received — Awaiting Approval | Beacons of Hope',
                'body_html': '<p>Hello {{ name }},</p><p>Thank you for registering with Beacons of Hope. Your account application has been received and is currently under administrative review.</p><p>You will receive another email as soon as an administrator approves your account.</p>',
                'body_text': 'Hello {{ name }},\n\nThank you for registering with Beacons of Hope. Your account is pending review.',
            },
            {
                'template_key': 'approved',
                'name': 'Account Approved',
                'subject': 'Your Beacons of Hope Account Has Been Approved!',
                'body_html': '<p>Hello {{ name }},</p><p>Great news! Your Beacons of Hope account has been approved by our administration.</p><p>You may now sign in, participate in mentorship cohorts, and access your member portal.</p>',
                'body_text': 'Hello {{ name }},\n\nGreat news! Your Beacons of Hope account has been approved.',
            },
            {
                'template_key': 'rejected',
                'name': 'Registration Application Update',
                'subject': 'Update on Your Beacons of Hope Registration',
                'body_html': '<p>Hello {{ name }},</p><p>Thank you for your interest in Beacons of Hope. Unfortunately, your registration could not be approved at this time.</p><p>If you believe this was in error, please reach out via our contact page.</p>',
                'body_text': 'Hello {{ name }},\n\nThank you for your interest. Unfortunately your application could not be approved at this time.',
            },
            {
                'template_key': 'password_reset',
                'name': 'Password Reset Request',
                'subject': 'Reset Your Beacons of Hope Password',
                'body_html': '<p>Hello {{ name }},</p><p>A password reset request was initiated for your Beacons of Hope account. Click the button or link below to set a new password:</p><p><a href="{{ reset_link }}" style="display:inline-block;padding:10px 20px;background:#d97706;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Reset Password</a></p><p style="font-size:12px;color:#64748b;">Or copy this link: {{ reset_link }}</p><p>This link expires in 24 hours.</p>',
                'body_text': 'Hello {{ name }},\n\nReset your password here: {{ reset_link }}\nExpires in 24 hours.',
            },
            {
                'template_key': 'role_changed',
                'name': 'Role & Privileges Updated',
                'subject': 'Your Role Has Been Updated on Beacons of Hope',
                'body_html': '<p>Hello {{ name }},</p><p>An administrator has updated your profile role to <strong>{{ role }}</strong>.</p><p>Your updated system access privileges and dashboard tools are now available upon sign in.</p>',
                'body_text': 'Hello {{ name }},\n\nYour profile role has been updated to {{ role }}.',
            },
            {
                'template_key': 'announcement',
                'name': 'Community Announcement',
                'subject': 'Community Announcement: {{ site_name }}',
                'body_html': '<p>Dear {{ name }},</p><p>{{ content }}</p><p>Stay connected with our Kisii community initiatives.</p>',
                'body_text': 'Dear {{ name }},\n\n{{ content }}',
            },
            {
                'template_key': 'volunteer_welcome',
                'name': 'Volunteer Mentorship Onboarding',
                'subject': 'Welcome to the Beacons Volunteer Mentorship Network',
                'body_html': '<p>Hello {{ name }},</p><p>Thank you for stepping up to mentor youth and women across Kisii County! Our coordination team will be in touch with your cohort schedule.</p>',
                'body_text': 'Hello {{ name }},\n\nThank you for joining our volunteer mentorship network.',
            },
            {
                'template_key': 'volunteer_application_invite',
                'name': 'Volunteer application received and account invitation',
                'subject': 'Volunteer Application Received ({{ reference_no }}) — Create Your {{ site_name }} Account',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for submitting your <strong>Volunteer Application</strong> to <strong>{{ site_name }}</strong>. '
                    'We have recorded your application and our coordination team will review it shortly.</p>'
                    '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0;font-size:14px;">'
                    '<p style="margin:0 0 8px 0;font-weight:bold;color:#0f172a;">Your Application Summary</p>'
                    '<p style="margin:4px 0;"><strong>Reference Number:</strong> {{ reference_no }}</p>'
                    '<p style="margin:4px 0;"><strong>Application Type:</strong> {{ application_role }}</p>'
                    '<p style="margin:4px 0;"><strong>Area / Opportunity:</strong> {{ role }}</p>'
                    '<p style="margin:4px 0;"><strong>Phone:</strong> {{ phone }}</p>'
                    '<p style="margin:4px 0;"><strong>Availability:</strong> {{ availability }}</p>'
                    '<p style="margin:4px 0;"><strong>Skills Summary:</strong> {{ skills_summary }}</p>'
                    '</div>'
                    '<p><strong>Create Your Volunteer Account:</strong><br>'
                    'Use the secure button below to set your password and activate your pending Volunteer account. '
                    'Your name and email will be pre-filled for you:</p>'
                    '<p style="margin:20px 0;"><a href="{{ invite_url }}" style="display:inline-block;padding:12px 24px;background:#d97706;color:#ffffff;text-decoration:none;border-radius:10px;font-weight:bold;">Create My Volunteer Account</a></p>'
                    '<p style="font-size:12px;color:#64748b;">Or copy and paste this single-use link into your browser (valid for 7 days):<br>{{ invite_url }}</p>'
                    '<p><strong>What happens next?</strong><br>'
                    'Once you set your password, your account will remain in <em>Pending Review</em> status until an administrator reviews and approves your application. '
                    'As soon as you are approved, we will email you and unlock your Volunteer Member Portal.</p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Thank you for submitting your Volunteer Application ({{ reference_no }}) to {{ site_name }}.\n\n'
                    'Application Details:\n'
                    '- Reference: {{ reference_no }}\n'
                    '- Type: {{ application_role }}\n'
                    '- Area / Opportunity: {{ role }}\n'
                    '- Availability: {{ availability }}\n\n'
                    'Create your Volunteer account using this secure single-use link (valid for 7 days):\n'
                    '{{ invite_url }}\n\n'
                    'What happens next: After you create your account, it will remain Pending until an administrator reviews and approves your application.'
                ),
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ role }}, {{ phone }}, {{ availability }}, {{ skills_summary }}, {{ invite_url }}, {{ site_name }}',
            },
            {
                'template_key': 'mentor_application_invite',
                'name': 'Mentor application received and account invitation',
                'subject': 'Mentor Application Received ({{ reference_no }}) — Create Your {{ site_name }} Account',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for applying to serve as a <strong>Mentor</strong> with <strong>{{ site_name }}</strong>. '
                    'Your mentorship application has been received by our programs team.</p>'
                    '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0;font-size:14px;">'
                    '<p style="margin:0 0 8px 0;font-weight:bold;color:#0f172a;">Your Mentor Application Summary</p>'
                    '<p style="margin:4px 0;"><strong>Reference Number:</strong> {{ reference_no }}</p>'
                    '<p style="margin:4px 0;"><strong>Application Type:</strong> {{ application_role }}</p>'
                    '<p style="margin:4px 0;"><strong>Mentorship Track / Area:</strong> {{ role }}</p>'
                    '<p style="margin:4px 0;"><strong>Phone:</strong> {{ phone }}</p>'
                    '<p style="margin:4px 0;"><strong>Availability:</strong> {{ availability }}</p>'
                    '<p style="margin:4px 0;"><strong>Skills &amp; Experience:</strong> {{ skills_summary }}</p>'
                    '</div>'
                    '<p><strong>Create Your Mentor Account:</strong><br>'
                    'Click the secure button below to set your password and complete your Mentor account setup. '
                    'Your name and email address are already pre-filled:</p>'
                    '<p style="margin:20px 0;"><a href="{{ invite_url }}" style="display:inline-block;padding:12px 24px;background:#059669;color:#ffffff;text-decoration:none;border-radius:10px;font-weight:bold;">Create My Mentor Account</a></p>'
                    '<p style="font-size:12px;color:#64748b;">Or copy and paste this single-use link into your browser (valid for 7 days):<br>{{ invite_url }}</p>'
                    '<p><strong>What happens next?</strong><br>'
                    'After you create your account, it will stay in <em>Pending Review</em> status while our team verifies your mentorship profile. '
                    'You will receive a confirmation email as soon as your Mentor account is approved and placed.</p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Thank you for submitting your Mentor Application ({{ reference_no }}) to {{ site_name }}.\n\n'
                    'Application Details:\n'
                    '- Reference: {{ reference_no }}\n'
                    '- Type: {{ application_role }}\n'
                    '- Mentorship Area: {{ role }}\n'
                    '- Availability: {{ availability }}\n\n'
                    'Create your Mentor account using this secure single-use link (valid for 7 days):\n'
                    '{{ invite_url }}\n\n'
                    'What happens next: After you create your account, it will stay Pending until an administrator reviews and approves your mentorship profile.'
                ),
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ role }}, {{ phone }}, {{ availability }}, {{ skills_summary }}, {{ invite_url }}, {{ site_name }}',
            },
            {
                'template_key': 'application_linked_existing_account',
                'name': 'Application Linked to Existing Account',
                'subject': 'Your {{ application_role }} Application ({{ reference_no }}) Has Been Linked to Your Account',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>We received your <strong>{{ application_role }}</strong> application (Reference: <strong>{{ reference_no }}</strong>) for <strong>{{ role }}</strong> at <strong>{{ site_name }}</strong>.</p>'
                    '<p>Because an account with your email address already exists on our platform, we have automatically linked this application to your existing account — no new sign-up is needed.</p>'
                    '<p style="margin:20px 0;"><a href="{{ login_url }}" style="display:inline-block;padding:12px 24px;background:#d97706;color:#ffffff;text-decoration:none;border-radius:10px;font-weight:bold;">Sign In to Your Account</a></p>'
                    '<p><strong>What happens next?</strong><br>'
                    'Our team will review your application and notify you by email as soon as your status is updated.</p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'We received your {{ application_role }} application ({{ reference_no }}) for {{ role }} at {{ site_name }}.\n'
                    'We have linked this application to your existing account. Sign in anytime at: {{ login_url }}\n\n'
                    'Our team will review your application and notify you once approved.'
                ),
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ role }}, {{ login_url }}, {{ site_name }}',
            },
            {
                'template_key': 'donation_receipt',
                'name': 'Official Donation Receipt (with PDF)',
                'subject': 'Official Donation Receipt {{ receipt_number }} — {{ site_name }}',
                'body_html': '<p>Dear {{ name }},</p><p>Thank you for your generous verified contribution of <strong>{{ amount }}</strong> via {{ payment_method }}.</p><p><strong>Official Receipt No:</strong> {{ receipt_number }}<br><strong>Transaction Reference:</strong> {{ reference }}<br><strong>M-Pesa Receipt:</strong> {{ mpesa_receipt }}</p><p>Your official PDF receipt is attached to this email, and you can also view it online anytime at <a href="{{ receipt_url }}">{{ receipt_url }}</a>.</p><p>Your generosity directly empowers youth digital skills and smart agriculture cohorts in Kisii County.</p>',
                'body_text': 'Dear {{ name }},\n\nThank you for your verified gift of {{ amount }}.\nReceipt: {{ receipt_number }}\nReference: {{ reference }}\nM-Pesa Receipt: {{ mpesa_receipt }}\nView online: {{ receipt_url }}',
            },
            {
                'template_key': 'recurring_donation_reminder',
                'name': 'Monthly Sustaining Gift Reminder',
                'subject': 'Your Monthly Gift Reminder — {{ site_name }}',
                'body_html': '<p>Hello {{ name }},</p><p>Thank you for being a monthly sustaining supporter of {{ site_name }}. Your monthly contribution of <strong>{{ amount }}</strong> is due today.</p><p>Because Safaricom M-Pesa requires your direct PIN authorization for every transfer, click below to trigger a fresh STK Push prompt or pause/cancel your plan anytime:</p><p><a href="{{ manage_url }}" style="display:inline-block;padding:10px 20px;background:#059669;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Confirm Monthly Gift or Manage Plan</a></p>',
                'body_text': 'Hello {{ name }},\n\nYour monthly gift of {{ amount }} to {{ site_name }} is due. Confirm via STK Push or pause/cancel here: {{ manage_url }}',
            },
            {
                'template_key': 'donation_failed_alert',
                'name': 'Donation Payment Update (Incomplete)',
                'subject': 'Payment Status Update ({{ reference }}) — {{ site_name }}',
                'body_html': '<p>Hello {{ name }},</p><p>Your recent contribution attempt (<strong>{{ reference }}</strong>) did not complete ({{ reason }}).</p><p>No funds were receipted. If you would like to retry, click here: <a href="{{ retry_url }}">{{ retry_url }}</a>.</p>',
                'body_text': 'Hello {{ name }},\n\nYour contribution attempt ({{ reference }}) did not complete: {{ reason }}. Retry anytime: {{ retry_url }}',
            },
            {
                'template_key': 'student_application_invite',
                'name': 'Student / Trainee application received and account invitation',
                'subject': 'Trainee Application Received ({{ reference_no }}) — Create Your {{ site_name }} Account',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for submitting your <strong>Student / Trainee Cohort Application</strong> to <strong>{{ site_name }}</strong>.</p>'
                    '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0;font-size:14px;">'
                    '<p style="margin:0 0 8px 0;font-weight:bold;color:#0f172a;">Your Application Summary</p>'
                    '<p style="margin:4px 0;"><strong>Reference Number:</strong> {{ reference_no }}</p>'
                    '<p style="margin:4px 0;"><strong>Program Pathway:</strong> {{ program }}</p>'
                    '<p style="margin:4px 0;"><strong>Training Cohort:</strong> {{ cohort }}</p>'
                    '<p style="margin:4px 0;"><strong>Phone / WhatsApp:</strong> {{ phone }}</p>'
                    '</div>'
                    '<p><strong>Create Your Student Account:</strong><br>'
                    'Click the secure button below to set your password and track your admission status online (valid for 7 days):</p>'
                    '<p style="margin:20px 0;"><a href="{{ invite_url }}" style="display:inline-block;padding:12px 24px;background:#d97706;color:#ffffff;text-decoration:none;border-radius:10px;font-weight:bold;">Create My Student Account</a></p>'
                    '<p style="font-size:12px;color:#64748b;">Or copy and paste this single-use link:<br>{{ invite_url }}</p>'
                    '<p><strong>What happens next?</strong><br>'
                    'Our Admissions Coordinator will review your application and notify you by email as soon as an admission decision is made.</p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Thank you for submitting your Student / Trainee Application ({{ reference_no }}) for {{ program }} ({{ cohort }}) at {{ site_name }}.\n\n'
                    'Create your Student account using this secure single-use link (valid for 7 days):\n'
                    '{{ invite_url }}\n\n'
                    'What happens next: Our Admissions Coordinator will review your application and notify you of the decision.'
                ),
                'variables_help': '{{ name }}, {{ reference_no }}, {{ program }}, {{ cohort }}, {{ phone }}, {{ invite_url }}, {{ site_name }}',
            },
            {
                'template_key': 'intern_application_invite',
                'name': 'Internship application received and account invitation',
                'subject': 'Internship Application Received ({{ reference_no }}) — Create Your {{ site_name }} Account',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for applying for an <strong>Internship / Academic Attachment</strong> with <strong>{{ site_name }}</strong>.</p>'
                    '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0;font-size:14px;">'
                    '<p style="margin:0 0 8px 0;font-weight:bold;color:#0f172a;">Your Internship Application Summary</p>'
                    '<p style="margin:4px 0;"><strong>Reference Number:</strong> {{ reference_no }}</p>'
                    '<p style="margin:4px 0;"><strong>Track / Area:</strong> {{ role }}</p>'
                    '<p style="margin:4px 0;"><strong>Availability:</strong> {{ availability }}</p>'
                    '</div>'
                    '<p><strong>Create Your Intern Account:</strong><br>'
                    'Click below to set your password and activate your pending Intern account (valid for 7 days):</p>'
                    '<p style="margin:20px 0;"><a href="{{ invite_url }}" style="display:inline-block;padding:12px 24px;background:#2563eb;color:#ffffff;text-decoration:none;border-radius:10px;font-weight:bold;">Create My Intern Account</a></p>'
                    '<p style="font-size:12px;color:#64748b;">Or copy this link: {{ invite_url }}</p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'We received your Internship Application ({{ reference_no }}) for {{ role }} at {{ site_name }}.\n'
                    'Create your Intern account here (valid for 7 days): {{ invite_url }}'
                ),
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ role }}, {{ availability }}, {{ invite_url }}, {{ site_name }}',
            },
            {
                'template_key': 'partner_proposal_received',
                'name': 'Institutional partnership proposal received and account invitation',
                'subject': 'Partnership Proposal Received ({{ reference_no }}) — {{ organization }} | {{ site_name }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for submitting an <strong>Institutional Partnership Proposal</strong> on behalf of <strong>{{ organization }}</strong> to <strong>{{ site_name }}</strong>.</p>'
                    '<p><strong>Reference Number:</strong> {{ reference_no }}<br><strong>Collaboration Scope:</strong> {{ support_type }}</p>'
                    '<p>If you do not yet have a Partner Portal account, you may create one using your secure single-use invitation link below (valid for 7 days):</p>'
                    '<p style="margin:20px 0;"><a href="{{ invite_url }}" style="display:inline-block;padding:12px 24px;background:#0f172a;color:#ffffff;text-decoration:none;border-radius:10px;font-weight:bold;">Access Partner Portal Setup</a></p>'
                    '<p>Our Partnerships Desk Lead will review your proposal and follow up shortly.</p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Thank you for submitting an Institutional Partnership Proposal ({{ reference_no }}) for {{ organization }}.\n'
                    'Set up your Partner Portal account here: {{ invite_url }}'
                ),
                'variables_help': '{{ name }}, {{ organization }}, {{ reference_no }}, {{ support_type }}, {{ invite_url }}, {{ site_name }}',
            },
            {
                'template_key': 'equipment_proposal_received',
                'name': 'Equipment proposal received and account invitation',
                'subject': 'Equipment & Hardware Proposal Received ({{ reference_no }}) — {{ organization }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for submitting an <strong>Equipment / Hardware Donation Proposal</strong> on behalf of <strong>{{ organization }}</strong> to <strong>{{ site_name }}</strong>.</p>'
                    '<p><strong>Reference Number:</strong> {{ reference_no }}<br><strong>Proposed Equipment Support:</strong> {{ support_type }}</p>'
                    '<p>Use the link below to create your Partner Portal account and track logistics (valid for 7 days):<br>'
                    '<a href="{{ invite_url }}">{{ invite_url }}</a></p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Thank you for submitting your Equipment & Hardware Proposal ({{ reference_no }}) for {{ organization }}.\n'
                    'Set up your Partner account here: {{ invite_url }}'
                ),
                'variables_help': '{{ name }}, {{ organization }}, {{ reference_no }}, {{ support_type }}, {{ invite_url }}, {{ site_name }}',
            },
            {
                'template_key': 'sponsor_proposal_received',
                'name': 'Sponsorship / Supporter proposal received and account invitation',
                'subject': 'Cohort Sponsorship Proposal Received ({{ reference_no }}) — {{ site_name }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for submitting a <strong>Cohort Sponsorship / Project Support Proposal</strong> ({{ reference_no }}) on behalf of <strong>{{ organization }}</strong>.</p>'
                    '<p>Set up your Sponsor &amp; Supporter Portal account here (valid for 7 days):<br>'
                    '<a href="{{ invite_url }}">{{ invite_url }}</a></p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Thank you for your Sponsorship Proposal ({{ reference_no }}) for {{ organization }}.\n'
                    'Set up your Supporter account here: {{ invite_url }}'
                ),
                'variables_help': '{{ name }}, {{ organization }}, {{ reference_no }}, {{ support_type }}, {{ invite_url }}, {{ site_name }}',
            },
            {
                'template_key': 'enquiry_received',
                'name': 'General enquiry confirmation',
                'subject': 'We Received Your Enquiry ({{ reference_no }}) — {{ site_name }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for contacting <strong>{{ site_name }}</strong> regarding <strong>{{ subject_line }}</strong>.</p>'
                    '<p>Your enquiry has been logged under reference number <strong>{{ reference_no }}</strong>. Our community communications desk will reply to you shortly.</p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Thank you for contacting {{ site_name }} regarding "{{ subject_line }}".\n'
                    'Your enquiry reference is {{ reference_no }}.'
                ),
                'variables_help': '{{ name }}, {{ reference_no }}, {{ subject_line }}, {{ site_name }}',
            },
            {
                'template_key': 'application_under_review',
                'name': 'Application Status: Under Review',
                'subject': 'Your Application ({{ reference_no }}) Is Under Review — {{ site_name }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Your <strong>{{ application_role }}</strong> application (Reference: <strong>{{ reference_no }}</strong>) is now actively <strong>Under Review</strong> by our coordination desk.</p>'
                    '<p>{{ feedback }}</p>'
                    '<p>We will email you as soon as a final decision is posted.</p>'
                ),
                'body_text': 'Hello {{ name }},\n\nYour {{ application_role }} application ({{ reference_no }}) is now Under Review.\n{{ feedback }}',
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ feedback }}, {{ site_name }}',
            },
            {
                'template_key': 'application_more_info_requested',
                'name': 'Application Status: More Information Requested',
                'subject': 'Action Needed on Your Application ({{ reference_no }}) — {{ site_name }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Our review team needs additional information regarding your <strong>{{ application_role }}</strong> application (<strong>{{ reference_no }}</strong>):</p>'
                    '<div style="background:#fffbeb;border:1px solid #fde68a;border-radius:10px;padding:14px;margin:14px 0;">{{ feedback }}</div>'
                    '<p>Please reply to this email or sign in to your Member Portal at <a href="{{ login_url }}">{{ login_url }}</a> to provide the requested details.</p>'
                ),
                'body_text': 'Hello {{ name }},\n\nOur team requested more information on your application ({{ reference_no }}):\n{{ feedback }}\n\nSign in at: {{ login_url }}',
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ feedback }}, {{ login_url }}, {{ site_name }}',
            },
            {
                'template_key': 'application_accepted_next_steps',
                'name': 'Application Accepted — Next Steps, Start Date, Login Link & Documents',
                'subject': 'Congratulations! Your {{ application_role }} Application ({{ reference_no }}) Is Accepted',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Congratulations! We are delighted to inform you that your <strong>{{ application_role }}</strong> application '
                    '(Reference: <strong>{{ reference_no }}</strong>) for <strong>{{ role }}</strong> at <strong>{{ site_name }}</strong> has been <strong>Accepted &amp; Approved</strong>.</p>'
                    '<div style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:12px;padding:16px;margin:16px 0;font-size:14px;">'
                    '<p style="margin:0 0 8px 0;font-weight:bold;color:#065f46;">Next Steps &amp; Onboarding Details</p>'
                    '<p style="margin:4px 0;"><strong>Reference Number:</strong> {{ reference_no }}</p>'
                    '<p style="margin:4px 0;"><strong>Placement / Cohort:</strong> {{ cohort }}</p>'
                    '<p style="margin:4px 0;"><strong>Start Date:</strong> {{ start_date }}</p>'
                    '<p style="margin:4px 0;"><strong>Member Portal Login:</strong> <a href="{{ login_url }}">{{ login_url }}</a></p>'
                    '<p style="margin:4px 0;"><strong>Documents to Bring on Reporting Day:</strong> {{ documents_to_bring }}</p>'
                    '</div>'
                    '<p>{{ feedback }}</p>'
                    '<p style="margin:20px 0;"><a href="{{ login_url }}" style="display:inline-block;padding:12px 24px;background:#059669;color:#ffffff;text-decoration:none;border-radius:10px;font-weight:bold;">Open My Member Portal</a></p>'
                ),
                'body_text': (
                    'Hello {{ name }},\n\n'
                    'Congratulations! Your {{ application_role }} application ({{ reference_no }}) for {{ role }} has been ACCEPTED.\n\n'
                    'Next Steps:\n'
                    '- Placement / Cohort: {{ cohort }}\n'
                    '- Start Date: {{ start_date }}\n'
                    '- Member Portal Login: {{ login_url }}\n'
                    '- Documents to Bring: {{ documents_to_bring }}\n\n'
                    '{{ feedback }}'
                ),
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ role }}, {{ cohort }}, {{ start_date }}, {{ login_url }}, {{ documents_to_bring }}, {{ feedback }}, {{ site_name }}',
            },
            {
                'template_key': 'application_waitlisted',
                'name': 'Application Status: Waitlisted',
                'subject': 'Your Application ({{ reference_no }}) Has Been Placed on the Priority Waitlist',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for your <strong>{{ application_role }}</strong> application (<strong>{{ reference_no }}</strong>) for <strong>{{ role }}</strong>.</p>'
                    '<p>Due to high demand, your application has been placed on our <strong>Priority Waitlist</strong>. Should a seat open up or when the next intake launches, we will contact you immediately.</p>'
                    '<p>{{ feedback }}</p>'
                ),
                'body_text': 'Hello {{ name }},\n\nYour {{ application_role }} application ({{ reference_no }}) has been placed on our Priority Waitlist.\n{{ feedback }}',
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ role }}, {{ feedback }}, {{ site_name }}',
            },
            {
                'template_key': 'application_rejected',
                'name': 'Application Status: Declined / Not Selected',
                'subject': 'Update on Your {{ application_role }} Application ({{ reference_no }}) — {{ site_name }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>Thank you for applying for <strong>{{ role }}</strong> (Reference: <strong>{{ reference_no }}</strong>) with <strong>{{ site_name }}</strong>.</p>'
                    '<p>After careful consideration, we are unable to offer you a placement in this intake cycle.</p>'
                    '<p>{{ feedback }}</p>'
                    '<p>We appreciate your interest in our community programs and encourage you to apply for future cohorts.</p>'
                ),
                'body_text': 'Hello {{ name }},\n\nThank you for your application ({{ reference_no }}). Unfortunately we are unable to offer a placement in this cycle.\n{{ feedback }}',
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ role }}, {{ feedback }}, {{ site_name }}',
            },
            {
                'template_key': 'staff_application_digest',
                'name': 'Staff Alert / Digest: New Application Submitted',
                'subject': '[{{ coordinator_title }}] New {{ application_role }} Application ({{ reference_no }}) — {{ name }}',
                'body_html': (
                    '<p>Hello {{ coordinator_title }},</p>'
                    '<p>A new <strong>{{ application_role }}</strong> submission has been routed to <strong>{{ destination_list }}</strong>:</p>'
                    '<ul>'
                    '<li><strong>Reference:</strong> {{ reference_no }}</li>'
                    '<li><strong>Applicant:</strong> {{ name }} ({{ email }} / {{ phone }})</li>'
                    '<li><strong>Context / Track:</strong> {{ role }}</li>'
                    '</ul>'
                    '<p><a href="{{ detail_url }}" style="display:inline-block;padding:10px 20px;background:#0f172a;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Review Application in Dashboard</a></p>'
                ),
                'body_text': (
                    'New {{ application_role }} Application ({{ reference_no }})\n'
                    'Applicant: {{ name }} ({{ email }} / {{ phone }})\n'
                    'Context: {{ role }}\n'
                    'Review at: {{ detail_url }}'
                ),
                'variables_help': '{{ coordinator_title }}, {{ application_role }}, {{ reference_no }}, {{ name }}, {{ email }}, {{ phone }}, {{ role }}, {{ destination_list }}, {{ detail_url }}',
            },
            {
                'template_key': 'incomplete_account_reminder',
                'name': 'Reminder: Complete Your Beacons of Hope Account Setup',
                'subject': 'Reminder: Activate Your {{ site_name }} Account for Application {{ reference_no }}',
                'body_html': (
                    '<p>Hello {{ name }},</p>'
                    '<p>We noticed you have not yet completed your account setup for your <strong>{{ application_role }}</strong> application (<strong>{{ reference_no }}</strong>).</p>'
                    '<p>Click below to set your password before your invitation link expires:<br>'
                    '<a href="{{ invite_url }}" style="display:inline-block;padding:10px 20px;background:#d97706;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Complete Account Setup</a></p>'
                ),
                'body_text': 'Hello {{ name }},\n\nReminder to complete your account setup for application {{ reference_no }}:\n{{ invite_url }}',
                'variables_help': '{{ name }}, {{ reference_no }}, {{ application_role }}, {{ invite_url }}, {{ site_name }}',
            },
        ]
        created_templates = []
        for d in defaults:
            tmpl, _ = cls.objects.get_or_create(
                template_key=d['template_key'],
                defaults=d,
            )
            created_templates.append(tmpl)
        return created_templates


class EmailLog(models.Model):
    """Audit log of all system emails sent via SMTP or background handlers."""

    STATUS_SENT = 'sent'
    STATUS_FAILED = 'failed'
    STATUS_PENDING = 'pending'
    STATUS_CHOICES = [
        (STATUS_SENT, 'Sent Successfully'),
        (STATUS_FAILED, 'Delivery Failed'),
        (STATUS_PENDING, 'Pending Background Queue'),
    ]

    recipient = models.EmailField()
    subject = models.CharField(max_length=250)
    body_content = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_SENT)
    error_message = models.TextField(blank=True)
    sent_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    sent_at = models.DateTimeField(auto_now_add=True)
    resend_count = models.PositiveIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-sent_at']

    def __str__(self):
        return f'[{self.status.upper()}] To {self.recipient}: {self.subject} ({self.sent_at.strftime("%Y-%m-%d %H:%M")})'


class NewsletterSubscriber(models.Model):
    """Community newsletter subscriber registry."""

    email = models.EmailField(unique=True)
    name = models.CharField(max_length=150, blank=True)
    is_active = models.BooleanField(default=True)
    subscribed_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ['-subscribed_at']

    def __str__(self):
        return f'{self.email} ({"Active" if self.is_active else "Unsubscribed"})'

import logging

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

logger = logging.getLogger(__name__)


def build_password_reset_url(user, request=None):
    """Generate a single-use, expiring password reset URL using Django's PasswordResetTokenGenerator."""
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    path = reverse('accounts:password_reset_confirm', kwargs={'uidb64': uid, 'token': token})
    if request is not None:
        return request.build_absolute_uri(path)
    base_url = getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000').rstrip('/')
    return f"{base_url}{path}"


def send_password_reset_link(user, request=None):
    """
    Generate a single-use PasswordResetTokenGenerator link, email it to the user,
    and update profile.last_reset_sent_at.
    """
    if not user.email:
        return False, "User does not have an email address configured."

    reset_url = build_password_reset_url(user, request=request)
    subject = "Reset your Beacons of Hope password"
    context = {
        'user': user,
        'reset_url': reset_url,
    }
    message = (
        f"Hello {user.get_full_name() or user.username},\n\n"
        f"An administrator or password reset request triggered a single-use, expiring password reset link for your Beacons of Hope account.\n\n"
        f"Click the link below to set a new password:\n{reset_url}\n\n"
        f"This link expires automatically and can only be used once.\n\n"
        f"Warm regards,\nBeacons of Hope Team"
    )
    try:
        html_message = render_to_string('accounts/emails/password_reset_admin_email.html', context)
    except Exception:
        html_message = None

    from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'Beacons of Hope <noreply@beaconsofhope.org>')
    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=from_email,
            recipient_list=[user.email],
            html_message=html_message,
            fail_silently=False,
        )
    except Exception as exc:
        logger.warning("Failed to send password reset email to %s: %s", user.email, exc)
        return False, str(exc)

    profile = getattr(user, 'profile', None)
    if profile is not None:
        profile.last_reset_sent_at = timezone.now()
        profile.save(update_fields=['last_reset_sent_at'])

    return True, reset_url


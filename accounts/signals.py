import logging

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import send_mail
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .models import Profile

logger = logging.getLogger(__name__)


def _safe_send_email(subject, message, recipient_list):
    recipients = [email for email in recipient_list if email]
    if not recipients:
        return
    from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'Beacons of Hope <noreply@beaconsofhope.org>')
    backend_name = getattr(settings, 'EMAIL_BACKEND', '')

    def _send():
        try:
            send_mail(
                subject=subject,
                message=message,
                from_email=from_email,
                recipient_list=recipients,
                fail_silently=False,
            )
        except Exception as exc:
            logger.warning("Email dispatch error (%s): %s", subject, exc)

    if 'locmem' in backend_name.lower():
        _send()
    else:
        try:
            from mailer.services import submit_background_email_task
            submit_background_email_task(_send)
        except Exception:
            _send()


def _safe_send_admin_registration_notice(username: str, full_name: str, email: str):
    """Query active staff recipients lazily inside background task so User.save() never blocks."""
    from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'Beacons of Hope <noreply@beaconsofhope.org>')
    backend_name = getattr(settings, 'EMAIL_BACKEND', '')

    def _send():
        try:
            admin_emails = list(
                User.objects.filter(is_staff=True, is_active=True)
                .exclude(email='')
                .values_list('email', flat=True)
            )
            if not admin_emails:
                return
            send_mail(
                subject=f"New User Registration Pending Approval: {username}",
                message=(
                    f"A new user has registered on Beacons of Hope and requires approval:\n\n"
                    f"Username: {username}\n"
                    f"Name: {full_name or 'Not provided'}\n"
                    f"Email: {email or 'Not provided'}\n\n"
                    "Please review and approve or reject this account in the Admin Command Center (/dashboard/users/)."
                ),
                from_email=from_email,
                recipient_list=admin_emails,
                fail_silently=False,
            )
        except Exception as exc:
            logger.warning("Admin registration notice email error (%s): %s", username, exc)

    if 'locmem' in backend_name.lower():
        _send()
    else:
        try:
            from mailer.services import submit_background_email_task
            submit_background_email_task(_send)
        except Exception:
            _send()


@receiver(pre_save, sender=Profile, dispatch_uid='accounts.capture_previous_profile_status')
def capture_previous_profile_status(sender, instance, update_fields=None, **kwargs):
    # Cheap scalar lookup only when status can actually change
    if update_fields is not None and 'status' not in update_fields:
        instance._previous_status = instance.status
        return
    if instance.pk:
        instance._previous_status = (
            Profile.objects.filter(pk=instance.pk).values_list('status', flat=True).first()
        )
    else:
        instance._previous_status = None


@receiver(post_save, sender=User, dispatch_uid='accounts.create_or_sync_user_profile')
def create_or_sync_user_profile(sender, instance, created, **kwargs):
    if created:
        if instance.is_superuser:
            role = Profile.ROLE_SUPER_ADMIN
            status = Profile.STATUS_APPROVED
            verified = True
        elif instance.is_staff:
            role = Profile.ROLE_ADMIN
            status = Profile.STATUS_APPROVED
            verified = True
        else:
            role = Profile.ROLE_USER
            status = Profile.STATUS_PENDING
            verified = False

        profile, profile_created = Profile.objects.get_or_create(
            user=instance,
            defaults={
                'role': role,
                'status': status,
                'email_verified': verified,
                'user_type': Profile.TYPE_SUPPORTER if role == Profile.ROLE_USER else Profile.TYPE_UNASSIGNED,
            },
        )
        profile.sync_role_and_groups(save_user=False)

        # Send automatic registration emails asynchronously for standard self-registered users
        if status == Profile.STATUS_PENDING and not getattr(instance, '_skip_registration_emails', False):
            if instance.email:
                _safe_send_email(
                    subject="Registration Received — Awaiting Approval | Beacons of Hope",
                    message=(
                        f"Hello {instance.get_full_name() or instance.username},\n\n"
                        "Thank you for registering with Beacons of Hope. Your account has been created and is "
                        "currently in Pending status awaiting administrator approval.\n\n"
                        "You will receive another email as soon as your account is approved.\n\n"
                        "Warm regards,\nBeacons of Hope Team"
                    ),
                    recipient_list=[instance.email],
                )
            _safe_send_admin_registration_notice(
                username=instance.username,
                full_name=instance.get_full_name(),
                email=instance.email or '',
            )
    else:
        if not hasattr(instance, 'profile'):
            role = Profile.ROLE_SUPER_ADMIN if instance.is_superuser else (
                Profile.ROLE_ADMIN if instance.is_staff else Profile.ROLE_USER
            )
            status = Profile.STATUS_APPROVED if (instance.is_superuser or instance.is_staff) else Profile.STATUS_PENDING
            Profile.objects.get_or_create(user=instance, defaults={'role': role, 'status': status})


@receiver(post_save, sender=Profile, dispatch_uid='accounts.notify_on_profile_status_change')
def notify_on_profile_status_change(sender, instance, created, **kwargs):
    previous_status = getattr(instance, '_previous_status', None)
    if created or previous_status == instance.status:
        return

    user = instance.user
    if not user.email or getattr(instance, '_skip_status_emails', False):
        return

    if instance.status == Profile.STATUS_APPROVED:
        _safe_send_email(
            subject="Your Beacons of Hope Account Is Approved!",
            message=(
                f"Hello {user.get_full_name() or user.username},\n\n"
                "Great news! Your Beacons of Hope account has been approved by an administrator.\n\n"
                "You can now sign in and access community features and your member portal.\n\n"
                "Warm regards,\nBeacons of Hope Team"
            ),
            recipient_list=[user.email],
        )
    elif instance.status == Profile.STATUS_REJECTED:
        reason_text = (
            f"\nReason provided: {instance.rejection_reason}\n"
            if instance.rejection_reason
            else "\n"
        )
        _safe_send_email(
            subject="Update on Your Beacons of Hope Registration",
            message=(
                f"Hello {user.get_full_name() or user.username},\n\n"
                "Thank you for your interest in Beacons of Hope. Unfortunately, your registration request "
                "could not be approved at this time."
                f"{reason_text}\n"
                "If you believe this was in error, please contact our team.\n\n"
                "Warm regards,\nBeacons of Hope Team"
            ),
            recipient_list=[user.email],
        )


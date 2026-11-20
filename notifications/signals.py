from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import NewsEvent
from gallery.models import Album
from mailer.models import EmailLog
from mailer.services import send_templated_email
from .models import ContactMessage, Notification, UserNotificationPreference


@receiver(post_save, sender=User, dispatch_uid='notifications.handle_user_creation_notifications')
def handle_user_creation_notifications(sender, instance, created, **kwargs):
    """Notify staff and applicant upon new user registration (idempotent, single-fire)."""
    if created:
        # Create user notification preferences
        UserNotificationPreference.objects.get_or_create(user=instance)

        # Notify applicant
        Notification.create_for_user(
            user=instance,
            title="Welcome to Beacons of Hope!",
            message="Your account registration has been received and is currently under administrative review.",
            link_url="/accounts/portal/",
            notification_type=Notification.TYPE_INFO,
        )

        # Send automated pending approval email asynchronously
        if instance.email:
            send_templated_email(
                template_key='pending_approval',
                recipient=instance.email,
                context={
                    'name': instance.first_name or instance.username,
                    'username': instance.username,
                },
                async_send=True,
            )

        # Notify administrators
        Notification.broadcast(
            title=f"New Registration: @{instance.username}",
            message=f"New member application received from {instance.email or instance.username}. Review profile.",
            link_url="/dashboard/users/",
            target_role="admin",
            notification_type=Notification.TYPE_INFO,
        )


@receiver(post_save, sender=ContactMessage, dispatch_uid='notifications.handle_contact_message_notification')
def handle_contact_message_notification(sender, instance, created, **kwargs):
    """Alert administrators when a visitor sends an inquiry through the contact form."""
    if created:
        Notification.broadcast(
            title=f"New Inquiry: {instance.name}",
            message=f"Subject: {instance.subject} ({instance.email})",
            link_url="/dashboard/notifications/",
            target_role="admin",
            notification_type=Notification.TYPE_INFO,
        )


@receiver(post_save, sender=EmailLog, dispatch_uid='notifications.handle_failed_email_notification')
def handle_failed_email_notification(sender, instance, created, update_fields=None, **kwargs):
    """Urgent alert to administrators once when an email transmission fails."""
    if instance.status != EmailLog.STATUS_FAILED:
        return
    if not created and update_fields is not None and 'status' not in update_fields:
        return
    if getattr(instance, '_failure_alert_sent', False):
        return
    instance._failure_alert_sent = True
    Notification.broadcast(
        title=f"Email Delivery Failed ({instance.recipient})",
        message=f"Subject: '{instance.subject}'. Error: {instance.error_message[:100]}",
        link_url="/dashboard/mailer/",
        target_role="admin",
        notification_type=Notification.TYPE_URGENT,
    )


@receiver(post_save, sender=Album, dispatch_uid='notifications.handle_album_published_notification')
def handle_album_published_notification(sender, instance, created, **kwargs):
    """Broadcast announcement to community members when a new visual session is published."""
    if created and instance.visibility == Album.VISIBILITY_PUBLIC:
        Notification.broadcast(
            title=f"New Visual Album: {instance.title}",
            message=f"Explore moments from our session in {instance.location} ({instance.date.strftime('%B %Y')}).",
            link_url=f"/gallery/album/{instance.slug}/",
            target_role="",
            notification_type=Notification.TYPE_SUCCESS,
        )


@receiver(post_save, sender=NewsEvent, dispatch_uid='notifications.handle_news_announcement_notification')
def handle_news_announcement_notification(sender, instance, created, **kwargs):
    """Broadcast announcement when official announcements or events are published."""
    if created and instance.status == 'published' and instance.category in ['announcement', 'event']:
        Notification.broadcast(
            title=f"Announcement: {instance.title}",
            message=instance.summary[:150],
            link_url="/news/",
            target_role="",
            notification_type=Notification.TYPE_INFO,
        )


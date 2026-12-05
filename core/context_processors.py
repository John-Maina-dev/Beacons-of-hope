from django.conf import settings as django_settings

from core.models import SiteSetting
from notifications.models import ContactMessage, Notification


def global_settings(request):
    """
    Expose SiteSetting singleton, unread notifications, and inbound messages globally.
    Safe against initial migrations where tables might not yet exist.
    """
    try:
        settings_obj = getattr(request, '_site_settings_obj', None)
        if settings_obj is None:
            settings_obj = SiteSetting.get_solo()
            request._site_settings_obj = settings_obj
    except Exception:
        settings_obj = None

    unread_notifications_count = 0
    unread_messages_count = 0
    recent_notifications = []
    is_super_admin = False
    can_edit_general = False
    can_delete_general = False
    can_edit_people = False
    can_delete_people = False
    can_edit_donations = False
    can_delete_donations = False
    can_edit_partnerships = False
    can_delete_partnerships = False
    can_edit_content = False
    can_delete_content = False
    can_manage_categories = False
    can_manage_roles = False
    trash_items_count = 0

    if request.user.is_authenticated:
        try:
            user = request.user
            profile = getattr(user, 'profile', None)
            user_role = profile.role if profile else 'user'

            from accounts.models import (
                is_superuser_or_superadmin,
                user_can_delete,
                user_can_edit,
                user_can_manage_categories,
                user_can_manage_roles,
            )
            is_super_admin = is_superuser_or_superadmin(user)
            can_edit_general = user_can_edit(user, 'general')
            can_delete_general = user_can_delete(user, 'general')
            can_edit_people = user_can_edit(user, 'people')
            can_delete_people = user_can_delete(user, 'people')
            can_edit_donations = user_can_edit(user, 'donations')
            can_delete_donations = user_can_delete(user, 'donations')
            can_edit_partnerships = user_can_edit(user, 'partnerships')
            can_delete_partnerships = user_can_delete(user, 'partnerships')
            can_edit_content = user_can_edit(user, 'content')
            can_delete_content = user_can_delete(user, 'content')
            can_manage_categories = user_can_manage_categories(user)
            can_manage_roles = user_can_manage_roles(user)

            from django.db.models import Q
            notif_qs = Notification.objects.filter(
                Q(recipient=user) | Q(is_broadcast=True, target_role__in=['', user_role])
            )
            recent_notifications = list(notif_qs.order_by('-created_at')[:5])
            if len(recent_notifications) < 5:
                unread_notifications_count = sum(1 for n in recent_notifications if not n.is_read)
            else:
                unread_notifications_count = notif_qs.filter(is_read=False).count()

            if user.is_staff or user.is_superuser:
                from django.db import connection
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            (SELECT COUNT(*) FROM notifications_contactmessage WHERE is_read = 0 AND is_archived = 0),
                            (SELECT COUNT(*) FROM volunteers_volunteerapplication WHERE is_deleted = 1)
                            + (SELECT COUNT(*) FROM admissions_traineeapplication WHERE is_deleted = 1)
                            + (SELECT COUNT(*) FROM donations_donation WHERE is_deleted = 1)
                            + (SELECT COUNT(*) FROM partnerships_partnershipproposal WHERE is_deleted = 1)
                            + (SELECT COUNT(*) FROM core_typedoption WHERE is_deleted = 1)
                        """
                    )
                    row = cursor.fetchone()
                    if row:
                        unread_messages_count = int(row[0] or 0)
                        trash_items_count = int(row[1] or 0)
        except Exception:
            pass

    analytics_id = (
        (settings_obj.google_analytics_id if settings_obj and settings_obj.google_analytics_id else '')
        or getattr(django_settings, 'GOOGLE_ANALYTICS_ID', '')
    )

    idle_timeout_minutes = (
        settings_obj.get_idle_timeout_minutes()
        if settings_obj
        else int(getattr(django_settings, 'SESSION_IDLE_TIMEOUT_MINUTES', 15) or 15)
    )

    from core.storage_utils import is_s3_configured

    return {
        'site_settings': settings_obj,
        'direct_s3_upload_enabled': is_s3_configured(),
        'is_vercel_runtime': bool(getattr(django_settings, 'IS_VERCEL', False)),
        'session_idle_timeout_minutes': idle_timeout_minutes,
        'session_idle_timeout_seconds': idle_timeout_minutes * 60,
        'google_analytics_id': analytics_id,
        'recaptcha_public_key': getattr(django_settings, 'RECAPTCHA_PUBLIC_KEY', ''),
        'unread_notifications_count': unread_notifications_count,
        'unread_messages_count': unread_messages_count,
        'header_recent_notifications': recent_notifications,
        'is_super_admin': is_super_admin,
        'can_edit_general': can_edit_general,
        'can_delete_general': can_delete_general,
        'can_edit_people': can_edit_people,
        'can_delete_people': can_delete_people,
        'can_edit_donations': can_edit_donations,
        'can_delete_donations': can_delete_donations,
        'can_edit_partnerships': can_edit_partnerships,
        'can_delete_partnerships': can_delete_partnerships,
        'can_edit_content': can_edit_content,
        'can_delete_content': can_delete_content,
        'can_manage_categories': can_manage_categories,
        'can_manage_roles': can_manage_roles,
        'trash_items_count': trash_items_count,
    }

from django.conf import settings
from django.db.models import Q


def site_settings(request):
    """Expose organisation details, site settings, and user notifications to every template."""
    from network.models import SiteSettings, SystemNotification

    try:
        settings_obj = SiteSettings.get_solo()
    except Exception:
        settings_obj = None

    site_dict = dict(getattr(settings, 'BOHN_SITE', {}))
    if settings_obj:
        site_dict['name'] = settings_obj.site_name
        site_dict['short_name'] = 'BoHN'
        site_dict['email'] = settings_obj.contact_email
        site_dict['phone'] = settings_obj.contact_phone
        site_dict['whatsapp_number'] = settings_obj.whatsapp_number
        site_dict['whatsapp_url'] = f"https://wa.me/{settings_obj.whatsapp_number}"
        site_dict['location'] = settings_obj.office_address
        site_dict['registration'] = settings_obj.registration_info
        site_dict['registration_number'] = 'CBO/KSI/2021/0147'
        site_dict['tagline'] = settings_obj.tagline
        site_dict['mission_statement'] = settings_obj.mission_statement
        site_dict['urgent_appeal_text'] = settings_obj.urgent_appeal_text
        site_dict['show_urgent_appeal_banner'] = settings_obj.show_urgent_appeal_banner

    unread_count = 0
    recent_notifications = []
    user_profile = None

    if request.user.is_authenticated:
        user_profile = getattr(request.user, 'profile', None)
        try:
            notifs = SystemNotification.objects.filter(
                Q(recipient=request.user) | Q(recipient__isnull=True)
            )
            unread_count = notifs.filter(is_read=False).count()
            recent_notifications = notifs[:5]
        except Exception:
            pass

    return {
        'site': site_dict,
        'site_settings': settings_obj,
        'unread_notifications_count': unread_count,
        'recent_notifications': recent_notifications,
        'user_profile': user_profile,
    }

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Notification, UserNotificationPreference


def _get_user_notifications_qs(user):
    """Return all notifications directed to user or broadcast to user's role."""
    profile = getattr(user, 'profile', None)
    user_role = profile.role if profile else 'user'
    return Notification.objects.filter(
        Q(recipient=user) | Q(is_broadcast=True, target_role__in=['', user_role])
    )


@login_required
def notification_list_view(request):
    """Full notifications center for authenticated users."""
    user = request.user
    notifications_qs = _get_user_notifications_qs(user).order_by('-created_at')

    type_filter = request.GET.get('type')
    if type_filter:
        notifications_qs = notifications_qs.filter(notification_type=type_filter)

    # User Preferences
    pref, _ = UserNotificationPreference.objects.get_or_create(user=user)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'mark_all_read':
            notifications_qs.filter(is_read=False).update(is_read=True)
            messages.success(request, "All notifications marked as read.")
            return redirect('notifications:list')
        elif action == 'save_preferences':
            pref.email_on_approval = request.POST.get('email_on_approval') == 'on'
            pref.email_on_role_change = request.POST.get('email_on_role_change') == 'on'
            pref.email_on_announcements = request.POST.get('email_on_announcements') == 'on'
            pref.email_on_new_albums = request.POST.get('email_on_new_albums') == 'on'
            pref.in_app_notifications = request.POST.get('in_app_notifications') == 'on'
            pref.save()
            messages.success(request, "Notification preferences updated.")
            return redirect('notifications:list')

    context = {
        'page_title': 'Notification Center',
        'notifications': notifications_qs[:50],
        'unread_count': notifications_qs.filter(is_read=False).count(),
        'type_filter': type_filter,
        'pref': pref,
    }
    return render(request, 'notifications/notification_list.html', context)


@login_required
def unread_count_ajax(request):
    """HTMX / AJAX polling endpoint returning current unread notification count."""
    count = _get_user_notifications_qs(request.user).filter(is_read=False).count()
    return JsonResponse({'unread_count': count})


@login_required
def latest_notifications_ajax(request):
    """AJAX endpoint for populating the navbar bell dropdown."""
    notifications = _get_user_notifications_qs(request.user).order_by('-created_at')[:6]
    items = []
    for n in notifications:
        items.append({
            'id': n.id,
            'title': n.title,
            'message': n.message[:120],
            'link_url': n.link_url or '#',
            'type': n.notification_type,
            'is_read': n.is_read,
            'time': n.created_at.strftime('%b %d, %H:%M'),
        })
    return JsonResponse({'items': items})


@login_required
@require_POST
def mark_notification_read_ajax(request, notif_id):
    """AJAX endpoint to mark a single notification as read."""
    notif = get_object_or_404(Notification, pk=notif_id)
    # Check permission
    if notif.recipient and notif.recipient != request.user and not request.user.is_staff:
        return JsonResponse({'status': 'forbidden'}, status=403)
    notif.is_read = True
    notif.save(update_fields=['is_read'])
    return JsonResponse({'status': 'success'})


@login_required
@require_POST
def mark_all_read_ajax(request):
    """AJAX endpoint to mark all notifications as read."""
    _get_user_notifications_qs(request.user).filter(is_read=False).update(is_read=True)
    return JsonResponse({'status': 'success'})

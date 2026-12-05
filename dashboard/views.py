import csv
import json
import os
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from accounts.mixins import AdminRequiredMixin, _get_or_ensure_profile, admin_required
from accounts.models import Profile
from accounts.tokens import send_password_reset_link
from core.models import (
    AuditLog,
    Category,
    ContentPage,
    FAQ,
    HeroSlide,
    HomeSection,
    ImpactStat,
    NewsEvent,
    PartnerLogo,
    SiteSetting,
    Story,
    StorySubmission,
    TeamMember,
    Testimonial,
)
from gallery.models import Album, MediaItem
from gallery.services import (
    process_external_video,
    process_uploaded_image,
    process_uploaded_video,
    validate_file_for_upload,
)
from mailer.models import EmailConfiguration, EmailLog, EmailTemplate, NewsletterSubscriber
from mailer.services import (
    _deliver_email_worker,
    render_branded_email,
    send_broadcast_email,
    send_templated_email,
    submit_background_email_task,
)
from notifications.models import AdminNotification, ContactMessage, Notification


def _get_dir_size(path):
    """Calculate directory size in bytes safely."""
    total = 0
    if os.path.exists(path):
        for dirpath, dirnames, filenames in os.walk(path):
            for f in filenames:
                fp = os.path.join(dirpath, f)
                try:
                    total += os.path.getsize(fp)
                except OSError:
                    pass
    return total


def _format_bytes(num):
    for unit in ['B', 'KB', 'MB', 'GB']:
        if abs(num) < 1024.0:
            return f"{num:3.1f} {unit}"
        num /= 1024.0
    return f"{num:.1f} TB"


# ==========================================
# 1. OVERVIEW & KPIS
# ==========================================
class OverviewView(AdminRequiredMixin, View):
    template_name = 'dashboard/overview.html'

    def get(self, request):
        now = timezone.now()
        thirty_days_ago = now - timedelta(days=30)

        total_users = User.objects.count()
        pending_users = Profile.objects.filter(status=Profile.STATUS_PENDING).count()
        total_stories = Story.objects.count()
        total_albums = Album.objects.count()
        total_media = MediaItem.objects.count()
        total_emails = EmailLog.objects.count()
        unread_messages = ContactMessage.objects.filter(is_read=False).count()

        # Signups Chart data over the past 14 days (1 grouped query instead of 14 per-day COUNT queries)
        from django.db.models.functions import TruncDate
        start_day = (now - timedelta(days=13)).date()
        signup_rows = (
            User.objects.filter(date_joined__date__gte=start_day)
            .annotate(day=TruncDate('date_joined'))
            .values('day')
            .annotate(total=Count('id'))
        )
        signup_map = {row['day']: row['total'] for row in signup_rows}
        dates_labels = []
        signups_counts = []
        for i in range(13, -1, -1):
            day = (now - timedelta(days=i)).date()
            dates_labels.append(day.strftime("%b %d"))
            signups_counts.append(int(signup_map.get(day, 0)))

        # Storage & System Health (cached for 5 min so overview never walks large media/ folders synchronously)
        from django.core.cache import cache as dj_cache
        storage_stats = dj_cache.get('bohn:dashboard_storage_stats')
        if not isinstance(storage_stats, dict):
            db_cfg = settings.DATABASES.get('default', {})
            db_path = str(db_cfg.get('NAME', '') or '')
            is_sqlite = 'sqlite3' in str(db_cfg.get('ENGINE', ''))
            storage_stats = {
                'db_size': os.path.getsize(db_path) if (is_sqlite and db_path and os.path.isfile(db_path)) else 0,
                'media_size': 0 if getattr(settings, 'USE_S3_MEDIA', False) else _get_dir_size(settings.MEDIA_ROOT),
                'cache_size': _get_dir_size(getattr(settings, 'CACHES', {}).get('default', {}).get('LOCATION', '')),
            }
            dj_cache.set('bohn:dashboard_storage_stats', storage_stats, 300)
        db_size = storage_stats['db_size']
        media_size = storage_stats['media_size']
        cache_size = storage_stats['cache_size']

        site_setting = SiteSetting.get_solo()

        recent_signups = User.objects.select_related('profile').order_by('-date_joined')[:6]
        recent_activity = AuditLog.objects.select_related('actor').order_by('-timestamp')[:8]
        recent_messages = ContactMessage.objects.order_by('-created_at')[:4]

        context = {
            'page_title': 'Overview & Operational KPIs',
            'total_users_count': total_users,
            'pending_users_count': pending_users,
            'total_stories_count': total_stories,
            'total_albums_count': total_albums,
            'total_media_count': total_media,
            'total_emails_count': total_emails,
            'unread_messages_count': unread_messages,
            'dates_labels_json': json.dumps(dates_labels),
            'signups_counts_json': json.dumps(signups_counts),
            'db_size_str': _format_bytes(db_size),
            'media_size_str': _format_bytes(media_size),
            'cache_size_str': _format_bytes(cache_size),
            'email_backend': settings.EMAIL_BACKEND.split('.')[-1],
            'site_setting': site_setting,
            'recent_signups': recent_signups,
            'recent_activity': recent_activity,
            'recent_messages': recent_messages,
        }
        return render(request, self.template_name, context)


# ==========================================
# 2. USER MANAGEMENT & ACTIONS
# ==========================================
class ManageUsersView(AdminRequiredMixin, View):
    template_name = 'dashboard/users.html'

    def get(self, request):
        from accounts.models import (
            RolePermission,
            user_can_delete,
            user_can_edit,
            user_can_manage_roles,
        )
        from django.contrib.auth.models import Group

        # Self-heal any User records missing a Profile so nobody ever vanishes from Manage Users
        missing_profile_users = User.objects.filter(profile__isnull=True)
        for orphan in missing_profile_users:
            _get_or_ensure_profile(orphan)

        query = request.GET.get('q', '').strip()
        status_filter = request.GET.get('status', 'all').strip().lower()
        role_filter = request.GET.get('role', '').strip()
        user_type_filter = request.GET.get('user_type', '').strip()
        date_from = request.GET.get('date_from', '').strip()
        date_to = request.GET.get('date_to', '').strip()
        sort_by = request.GET.get('sort', '-date_joined').strip()

        base_qs = User.objects.select_related('profile').prefetch_related('groups').filter(
            Q(profile__is_deleted=False) | Q(profile__isnull=True)
        )

        # Accurate status-tab counts across ALL non-deleted accounts in ONE aggregated query (was 6 COUNT queries)
        agg_counts = base_qs.aggregate(
            all_cnt=Count('id'),
            pending_cnt=Count('id', filter=Q(profile__status=Profile.STATUS_PENDING)),
            approved_cnt=Count('id', filter=Q(profile__status=Profile.STATUS_APPROVED)),
            rejected_cnt=Count('id', filter=Q(profile__status=Profile.STATUS_REJECTED)),
            suspended_cnt=Count('id', filter=Q(profile__status=Profile.STATUS_SUSPENDED)),
            unverified_cnt=Count('id', filter=Q(profile__email_verified=False) | Q(profile__isnull=True)),
        )
        status_counts = {
            'all': agg_counts['all_cnt'] or 0,
            'pending': agg_counts['pending_cnt'] or 0,
            'approved': agg_counts['approved_cnt'] or 0,
            'rejected': agg_counts['rejected_cnt'] or 0,
            'suspended': agg_counts['suspended_cnt'] or 0,
            'unverified': agg_counts['unverified_cnt'] or 0,
        }

        users_qs = base_qs

        if query:
            users_qs = users_qs.filter(
                Q(username__icontains=query)
                | Q(email__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(profile__phone__icontains=query)
            )

        if status_filter == 'unverified':
            users_qs = users_qs.filter(Q(profile__email_verified=False) | Q(profile__isnull=True))
        elif status_filter and status_filter != 'all' and status_filter in dict(Profile.STATUS_CHOICES):
            users_qs = users_qs.filter(profile__status=status_filter)

        if role_filter:
            if role_filter.startswith('group:'):
                grp_id = role_filter.split(':', 1)[1]
                if grp_id.isdigit():
                    users_qs = users_qs.filter(groups__id=int(grp_id))
            elif role_filter == Profile.ROLE_SUPER_ADMIN:
                users_qs = users_qs.filter(Q(profile__role=Profile.ROLE_SUPER_ADMIN) | Q(is_superuser=True))
            elif role_filter == Profile.ROLE_ADMIN:
                users_qs = users_qs.filter(
                    Q(profile__role=Profile.ROLE_ADMIN) | (Q(is_staff=True) & Q(is_superuser=False))
                )
            elif role_filter in dict(Profile.ROLE_CHOICES):
                users_qs = users_qs.filter(profile__role=role_filter)

        if user_type_filter:
            if user_type_filter == 'unassigned':
                users_qs = users_qs.filter(
                    profile__user_type__in=['', Profile.TYPE_UNASSIGNED],
                    profile__is_student=False,
                    profile__is_volunteer=False,
                    profile__is_mentor=False,
                    profile__is_donor=False,
                    profile__is_partner=False,
                    is_superuser=False,
                    is_staff=False,
                )
            elif user_type_filter == 'both':
                users_qs = users_qs.filter(profile__is_volunteer=True, profile__is_mentor=True)
            elif user_type_filter == 'admin':
                users_qs = users_qs.filter(Q(is_staff=True) | Q(profile__role=Profile.ROLE_ADMIN)).filter(is_superuser=False)
            elif user_type_filter == 'super_admin':
                users_qs = users_qs.filter(Q(is_superuser=True) | Q(profile__role=Profile.ROLE_SUPER_ADMIN))
            elif user_type_filter == Profile.TYPE_VOLUNTEER:
                users_qs = users_qs.filter(Q(profile__user_type=Profile.TYPE_VOLUNTEER) | Q(profile__is_volunteer=True))
            elif user_type_filter == Profile.TYPE_MENTOR:
                users_qs = users_qs.filter(Q(profile__user_type=Profile.TYPE_MENTOR) | Q(profile__is_mentor=True))
            elif user_type_filter == Profile.TYPE_STUDENT:
                users_qs = users_qs.filter(Q(profile__user_type=Profile.TYPE_STUDENT) | Q(profile__is_student=True))
            elif user_type_filter == Profile.TYPE_DONOR:
                users_qs = users_qs.filter(Q(profile__user_type=Profile.TYPE_DONOR) | Q(profile__is_donor=True))
            elif user_type_filter == Profile.TYPE_PARTNER:
                users_qs = users_qs.filter(Q(profile__user_type=Profile.TYPE_PARTNER) | Q(profile__is_partner=True))
            elif user_type_filter in dict(Profile.USER_TYPE_CHOICES):
                users_qs = users_qs.filter(profile__user_type=user_type_filter)

        from django.utils.dateparse import parse_date
        parsed_from = parse_date(date_from) if date_from else None
        parsed_to = parse_date(date_to) if date_to else None
        if parsed_from:
            users_qs = users_qs.filter(date_joined__date__gte=parsed_from)
        if parsed_to:
            users_qs = users_qs.filter(date_joined__date__lte=parsed_to)

        sort_map = {
            '-date_joined': ('-date_joined',),
            'date_joined': ('date_joined',),
            'username': ('first_name', 'last_name', 'username'),
            '-last_login': ('-last_login', '-date_joined'),
            'status': ('profile__status', '-date_joined'),
        }
        order_fields = sort_map.get(sort_by, ('-date_joined',))
        users_qs = users_qs.distinct().order_by(*order_fields)

        paginator = Paginator(users_qs, 20)
        page_obj = paginator.get_page(request.GET.get('page'))

        unassigned_users_count = base_qs.filter(
            is_superuser=False,
            is_staff=False,
            profile__user_type='',
            profile__is_student=False,
            profile__is_volunteer=False,
            profile__is_mentor=False,
            profile__is_donor=False,
            profile__is_partner=False,
        ).count()

        non_empty_user_types = [
            (code, label) for code, label in Profile.USER_TYPE_CHOICES if code
        ]
        custom_groups = list(Group.objects.exclude(name__in=('SuperAdmin', 'Admin', 'User')).order_by('name'))

        context = {
            'page_title': 'User Verification & Role Management',
            'page_obj': page_obj,
            'users': page_obj.object_list,
            'is_paginated': page_obj.has_other_pages(),
            'paginator': paginator,
            'total_filtered_count': paginator.count,
            'query': query,
            'status_filter': status_filter or 'all',
            'role_filter': role_filter,
            'user_type_filter': user_type_filter,
            'date_from': date_from,
            'date_to': date_to,
            'sort_by': sort_by,
            'status_counts': status_counts,
            'pending_users_count': status_counts['pending'],
            'unassigned_users_count': unassigned_users_count,
            'status_choices': Profile.STATUS_CHOICES,
            'role_choices': Profile.ROLE_CHOICES,
            'user_type_choices': non_empty_user_types,
            'custom_groups': custom_groups,
            'admin_role_perms': RolePermission.get_for_role(Profile.ROLE_ADMIN),
            'user_role_perms': RolePermission.get_for_role(Profile.ROLE_USER),
            'can_manage_roles': user_can_manage_roles(request.user),
            'can_edit_people': user_can_edit(request.user, 'people'),
            'can_delete_people': user_can_delete(request.user, 'people'),
        }
        return render(request, self.template_name, context)

    def post(self, request):
        from django.core.exceptions import PermissionDenied, ValidationError
        from accounts.models import (
            is_last_superuser,
            is_superuser_or_superadmin,
            user_can_edit,
            user_can_manage_roles,
        )
        from accounts.services import change_user_roles, handle_user_deactivation, place_user

        action = (request.POST.get('action') or '').strip()
        selected_ids = request.POST.getlist('selected_users')
        single_user_id = request.POST.get('user_id')

        if single_user_id:
            target_users = list(User.objects.select_related('profile').filter(pk=single_user_id))
        elif selected_ids:
            target_users = list(User.objects.select_related('profile').filter(pk__in=selected_ids))
        else:
            messages.warning(request, "Please select at least one user.")
            return redirect('dashboard:users')

        if not target_users:
            messages.warning(request, "No matching user account found.")
            return redirect('dashboard:users')

        actor_is_super = is_superuser_or_superadmin(request.user)

        if action in ('approve', 'reject', 'suspend', 'reactivate', 'verify_email', 'change_user_type') and not actor_is_super:
            if any(is_superuser_or_superadmin(u) for u in target_users):
                raise PermissionDenied("Only a Super Admin can modify or suspend a Super Admin account.")

        if action == 'approve':
            count = 0
            for u in target_users:
                prof = _get_or_ensure_profile(u)
                prof.mark_approved(actor=request.user, request=request)
                count += 1
            AuditLog.log("USER_APPROVED", actor=request.user, details=f"Approved {count} user(s)", request=request)
            messages.success(request, f"{count} user(s) approved, verified, and notified.")

        elif action == 'verify_email':
            now = timezone.now()
            count = 0
            for u in target_users:
                prof = _get_or_ensure_profile(u)
                if not prof.email_verified:
                    prof.email_verified = True
                    prof.email_verified_at = now
                    prof.save(update_fields=['email_verified', 'email_verified_at', 'updated_at'])
                    count += 1
            AuditLog.log("USER_EMAIL_VERIFIED", actor=request.user, details=f"Marked {count} account(s) email-verified", request=request)
            messages.success(request, f"Marked {count} user account(s) as Email Verified.")

        elif action == 'reject':
            reason = request.POST.get('rejection_reason', '').strip()
            count = 0
            for u in target_users:
                if u.pk == request.user.pk or is_last_superuser(u):
                    continue
                if is_superuser_or_superadmin(u) and not actor_is_super:
                    raise PermissionDenied("Only a Super Admin can reject another Super Admin.")
                prof = _get_or_ensure_profile(u)
                prof.mark_rejected(reason=reason)
                handle_user_deactivation(u, new_status=Profile.STATUS_REJECTED, actor=request.user, reason=reason, request=request)
                count += 1
            AuditLog.log("USER_REJECTED", actor=request.user, details=f"Rejected {count} user(s): {reason}", request=request)
            messages.warning(request, f"{count} user(s) marked as Rejected.")

        elif action == 'suspend':
            count = 0
            for u in target_users:
                if u.pk == request.user.pk or is_last_superuser(u):
                    continue
                if is_superuser_or_superadmin(u) and not actor_is_super:
                    raise PermissionDenied("Only a Super Admin can suspend another Super Admin.")
                prof = _get_or_ensure_profile(u)
                prof.mark_suspended()
                handle_user_deactivation(u, new_status=Profile.STATUS_SUSPENDED, actor=request.user, request=request)
                count += 1
            AuditLog.log("USER_SUSPENDED", actor=request.user, details=f"Suspended {count} user(s)", request=request)
            messages.warning(request, f"{count} user(s) suspended.")

        elif action == 'reactivate':
            count = 0
            for u in target_users:
                prof = _get_or_ensure_profile(u)
                if not u.is_active:
                    u.is_active = True
                    u.save(update_fields=['is_active'])
                prof.mark_approved(actor=request.user, request=request)
                count += 1
            AuditLog.log("USER_REACTIVATED", actor=request.user, details=f"Reactivated {count} user(s)", request=request)
            messages.success(request, f"{count} user(s) reactivated.")

        elif action == 'send_reset':
            sent = 0
            failed = 0
            for u in target_users:
                ok, _ = send_password_reset_link(u, request=request)
                if ok:
                    sent += 1
                else:
                    failed += 1
            AuditLog.log("PASSWORD_RESET_DISPATCHED", actor=request.user, details=f"Sent reset links to {sent} user(s)", request=request)
            if sent:
                messages.success(request, f"Single-use password reset link sent to {sent} user(s).")
            if failed:
                messages.error(request, f"Could not send reset link to {failed} user(s).")

        elif action in ('change_role', 'bulk_change_role'):
            if not user_can_manage_roles(request.user):
                raise PermissionDenied("You do not have permission to change user roles.")

            new_role = (request.POST.get('new_role') or '').strip()
            community_roles = request.POST.getlist('community_roles')
            confirm_superadmin = (request.POST.get('confirm_superadmin') or '').strip()

            updated = 0
            warnings = []
            for target_user in target_users:
                try:
                    res = change_user_roles(
                        target_user,
                        actor=request.user,
                        new_role=new_role or None,
                        community_roles=community_roles if ('community_roles' in request.POST or community_roles) else None,
                        confirm_superadmin=confirm_superadmin,
                        request=request,
                        send_notifications=True,
                    )
                    updated += 1
                    if res.get('email_warning'):
                        warnings.append(res['email_warning'])
                except PermissionDenied:
                    raise
                except ValidationError as exc:
                    messages.error(request, f"@{target_user.username}: {'; '.join(exc.messages)}")

            if updated:
                messages.success(request, f"Updated role & placement for {updated} user(s).")
            for warn in dict.fromkeys(warnings):
                messages.warning(request, warn)

        elif action == 'change_user_type' and single_user_id:
            new_user_type = request.POST.get('new_user_type', '').strip()
            target_user = target_users[0]
            also_vol = True if new_user_type == 'both' else None
            also_mnt = True if new_user_type == 'both' else None
            place_user(
                target_user,
                actor=request.user,
                new_user_type=new_user_type,
                also_volunteer=also_vol,
                also_mentor=also_mnt,
                send_notifications=False,
                request=request,
            )
            target_user.profile.refresh_from_db()
            messages.success(
                request,
                f"Placement for @{target_user.username} updated to {target_user.profile.placement_badge_label}.",
            )

        return redirect('dashboard:users')


@admin_required
def export_users_csv(request):
    """Export filtered or all registered users to CSV."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="beacons_of_hope_users.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'ID', 'Username', 'Email', 'First Name', 'Last Name', 'Phone',
        'Role', 'Account Type', 'Status', 'Email Verified', 'Date Joined', 'Last Login', 'Last Reset Sent',
    ])

    users = User.objects.select_related('profile').filter(
        Q(profile__is_deleted=False) | Q(profile__isnull=True)
    ).order_by('-date_joined')
    for u in users:
        prof = getattr(u, 'profile', None)
        role = prof.get_role_display() if prof else 'User'
        acc_type = prof.placement_badge_label if prof else 'User / Supporter'
        status = prof.get_status_display() if prof else 'Pending'
        verified = 'Yes' if (prof and prof.email_verified) else 'No'
        phone = prof.phone if prof else ''
        last_login = u.last_login.strftime('%Y-%m-%d %H:%M') if u.last_login else ''
        last_reset = prof.last_reset_sent_at.strftime('%Y-%m-%d %H:%M') if prof and prof.last_reset_sent_at else ''
        writer.writerow([
            u.id, u.username, u.email, u.first_name, u.last_name, phone,
            role, acc_type, status, verified, u.date_joined.strftime('%Y-%m-%d %H:%M'), last_login, last_reset,
        ])

    AuditLog.log("USERS_CSV_EXPORTED", actor=request.user, details="Exported users CSV", request=request)
    return response


@admin_required
def impersonate_user_view(request, user_id):
    """Superuser only: log in as target user to verify views and workflows."""
    from accounts.models import is_superuser_or_superadmin

    if not is_superuser_or_superadmin(request.user):
        return HttpResponseForbidden("Only Super Admins can impersonate accounts.")

    target_user = get_object_or_404(User, pk=user_id)
    if is_superuser_or_superadmin(target_user):
        messages.error(request, "Cannot impersonate fellow Super Admins.")
        return redirect('dashboard:users')

    real_admin_id = request.user.pk
    AuditLog.log("IMPERSONATION_STARTED", actor=request.user, target_model="User", target_id=target_user.pk, details=f"Started impersonating {target_user.username}", request=request)
    login(request, target_user)
    request.session['impersonator_id'] = real_admin_id
    messages.info(request, f"You are now impersonating {target_user.username}. Use the banner link to return.")
    return redirect('accounts:portal')


@admin_required
def delete_user_view(request, user_id):
    """Delete a user account with confirmation, protecting the active user and the last Super Admin."""
    from accounts.models import is_last_superuser, is_superuser_or_superadmin, user_can_delete
    from django.core.exceptions import PermissionDenied

    if not user_can_delete(request.user, 'people'):
        raise PermissionDenied("Your role does not have permission to delete user accounts.")

    target_user = get_object_or_404(User, pk=user_id)
    if target_user.pk == request.user.pk:
        messages.error(request, "You cannot delete your own active account.")
        return redirect('dashboard:users')

    if is_superuser_or_superadmin(target_user) and not is_superuser_or_superadmin(request.user):
        raise PermissionDenied("Only a Super Admin can delete another Super Admin.")

    if is_last_superuser(target_user):
        messages.error(request, "Cannot delete the last Super Admin in the system.")
        return redirect('dashboard:users')

    if request.method == 'POST':
        username = target_user.username
        old_data = {'username': username, 'email': target_user.email}
        target_user.delete()
        AuditLog.log(
            "USER_DELETED",
            actor=request.user,
            target_model="User",
            target_id=user_id,
            details=f"Deleted user account: {username}",
            request=request,
            old_values=old_data,
        )
        messages.success(request, f"User account '{username}' has been removed.")
        return redirect('dashboard:users')

    return render(request, 'dashboard/confirm_delete.html', {
        'page_title': f'Confirm Deletion of User: {target_user.username}',
        'item_title': f'User: {target_user.username} ({target_user.email})',
        'cancel_url': 'dashboard:users',
    })


# ==========================================
# 3. HOMEPAGE & BRANDING SETTINGS
# ==========================================
@admin_required
def home_settings_view(request):
    """Manage Hero Slides, Section Toggles, Impact Stats, Testimonials, Team, and Partners."""
    from django.core.exceptions import ValidationError
    from gallery.services import _inspect_and_validate_image

    if request.method == 'POST':
        action = request.POST.get('action')
        is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'

        # Add Hero Slide
        if action == 'add_slide':
            from core.storage_utils import consume_direct_upload_for_field
            from gallery.tasks import enqueue_model_image_variants
            title = request.POST.get('title', '').strip()
            subtitle = request.POST.get('subtitle', '').strip()
            badge = request.POST.get('badge', '').strip()
            p_text = request.POST.get('primary_button_text', 'Learn More').strip()
            p_url = request.POST.get('primary_button_url', '/about/').strip()
            s_text = request.POST.get('secondary_button_text', '').strip()
            s_url = request.POST.get('secondary_button_url', '').strip()
            overlay = int(request.POST.get('overlay_opacity', 50))
            text_pos = request.POST.get('text_position', 'center')
            image = request.FILES.get('image')
            direct_image_key = None

            if image:
                try:
                    _inspect_and_validate_image(image)
                except ValidationError as exc:
                    msg = ' '.join(exc.messages)
                    if is_ajax:
                        return JsonResponse({'status': 'error', 'message': msg}, status=400)
                    messages.error(request, msg)
                    return redirect('dashboard:home_settings')
            else:
                try:
                    direct_image_key = consume_direct_upload_for_field(request, 'image', allowed_prefixes=('hero_slides/',))
                except ValidationError as exc:
                    messages.error(request, ' '.join(exc.messages))
                    return redirect('dashboard:home_settings')

            if title and subtitle:
                slide = HeroSlide.objects.create(
                    title=title,
                    subtitle=subtitle,
                    badge=badge,
                    primary_button_text=p_text,
                    primary_button_url=p_url,
                    secondary_button_text=s_text,
                    secondary_button_url=s_url,
                    overlay_opacity=overlay,
                    text_position=text_pos,
                    image=image or direct_image_key,
                    order=HeroSlide.objects.count() + 1,
                )
                if slide.image:
                    enqueue_model_image_variants('core', 'HeroSlide', slide.pk)
                AuditLog.log("HERO_SLIDE_CREATED", actor=request.user, details=f"Created slide: {title}", request=request)
                messages.success(request, "New Hero Slide successfully published.")
            else:
                messages.error(request, "Slide title and subtitle are required.")

        # Add Impact Stat
        elif action == 'add_stat':
            label = request.POST.get('label', '').strip()
            number = int(request.POST.get('number', 100))
            suffix = request.POST.get('suffix', '').strip()
            icon = request.POST.get('icon', 'users').strip()
            if label:
                ImpactStat.objects.create(label=label, number=number, suffix=suffix, icon=icon, order=ImpactStat.objects.count() + 1)
                messages.success(request, f"Impact counter '{label}' added.")

        # Add Testimonial
        elif action == 'add_testimonial':
            from core.storage_utils import consume_direct_upload_for_field
            from gallery.tasks import enqueue_model_image_variants
            author_name = request.POST.get('author_name', '').strip()
            author_role = request.POST.get('author_role', '').strip()
            quote = request.POST.get('quote', '').strip()
            rating = int(request.POST.get('rating', 5))
            photo = request.FILES.get('author_photo')
            direct_photo_key = None
            if photo:
                try:
                    _inspect_and_validate_image(photo)
                except ValidationError as exc:
                    messages.error(request, ' '.join(exc.messages))
                    return redirect('dashboard:home_settings')
            else:
                try:
                    direct_photo_key = consume_direct_upload_for_field(request, 'author_photo', allowed_prefixes=('testimonials/',))
                except ValidationError as exc:
                    messages.error(request, ' '.join(exc.messages))
                    return redirect('dashboard:home_settings')
            if author_name and quote:
                t_obj = Testimonial.objects.create(author_name=author_name, author_role=author_role, quote=quote, rating=rating, author_photo=photo or direct_photo_key)
                if t_obj.author_photo:
                    enqueue_model_image_variants('core', 'Testimonial', t_obj.pk)
                messages.success(request, f"Testimonial from '{author_name}' added.")

        # Add Team Member (supports both full POST and instant AJAX add)
        elif action == 'add_team':
            from core.storage_utils import consume_direct_upload_for_field
            from gallery.tasks import enqueue_model_image_variants
            name = request.POST.get('name', '').strip()
            role = (request.POST.get('role_title') or request.POST.get('role') or '').strip()
            bio = request.POST.get('bio', '').strip()
            photo = request.FILES.get('photo')
            direct_team_key = None
            if photo:
                try:
                    _inspect_and_validate_image(photo)
                except ValidationError as exc:
                    msg = ' '.join(exc.messages)
                    if is_ajax:
                        return JsonResponse({'status': 'error', 'message': msg}, status=400)
                    messages.error(request, msg)
                    return redirect('dashboard:home_settings')
            else:
                try:
                    direct_team_key = consume_direct_upload_for_field(request, 'photo', allowed_prefixes=('team/',))
                except ValidationError as exc:
                    msg = ' '.join(exc.messages)
                    if is_ajax:
                        return JsonResponse({'status': 'error', 'message': msg}, status=400)
                    messages.error(request, msg)
                    return redirect('dashboard:home_settings')
            if name and role:
                tm = TeamMember.objects.create(name=name, role=role, bio=bio, photo=photo or direct_team_key)
                if tm.photo:
                    enqueue_model_image_variants('core', 'TeamMember', tm.pk)
                AuditLog.log("TEAM_MEMBER_CREATED", actor=request.user, target_model="TeamMember", target_id=tm.pk, details=f"Added team member: {name}", request=request)
                if is_ajax:
                    return JsonResponse({
                        'status': 'success',
                        'message': f"Team member '{name}' added.",
                        'item': {
                            'id': tm.pk,
                            'name': tm.name,
                            'role': tm.role,
                            'bio': tm.bio,
                            'display_photo_url': tm.display_photo_url,
                        },
                    })
                messages.success(request, f"Team member '{name}' added.")
            else:
                if is_ajax:
                    return JsonResponse({'status': 'error', 'message': 'Full Name and Role / Title are required.'}, status=400)
                messages.error(request, "Full Name and Role / Title are required to add a team member.")

        # Add Partner Logo
        elif action == 'add_partner':
            from core.storage_utils import consume_direct_upload_for_field
            name = request.POST.get('name', '').strip()
            url = request.POST.get('website_url', '').strip()
            logo = request.FILES.get('logo')
            try:
                direct_logo_key = None if logo else consume_direct_upload_for_field(request, 'logo', allowed_prefixes=('partners/',))
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
                return redirect('dashboard:home_settings')
            if name and (logo or direct_logo_key):
                PartnerLogo.objects.create(name=name, website_url=url, logo=logo or direct_logo_key)
                messages.success(request, f"Partner logo '{name}' uploaded.")

        return redirect('dashboard:home_settings')

    slides = HeroSlide.objects.order_by('order', '-created_at')
    sections = HomeSection.objects.order_by('order')
    stats = ImpactStat.objects.order_by('order')
    testimonials = Testimonial.objects.order_by('order')
    team_qs = TeamMember.objects.order_by('order', 'name')
    team_paginator = Paginator(team_qs, 20)
    team_page = team_paginator.get_page(request.GET.get('team_page'))
    partners = PartnerLogo.objects.order_by('order')

    context = {
        'page_title': 'Homepage Hero Slider & Section Configuration',
        'slides': slides,
        'sections': sections,
        'stats': stats,
        'testimonials': testimonials,
        'team': team_page.object_list,
        'team_page': team_page,
        'team_total_count': team_paginator.count,
        'partners': partners,
    }
    return render(request, 'dashboard/home_settings.html', context)


@admin_required
def delete_hero_slide(request, slide_id):
    slide = get_object_or_404(HeroSlide, pk=slide_id)
    title = slide.title
    slide.delete()
    AuditLog.log("HERO_SLIDE_DELETED", actor=request.user, details=f"Deleted slide: {title}", request=request)
    messages.warning(request, f"Slide '{title}' removed.")
    return redirect('dashboard:home_settings')


@admin_required
def toggle_home_section(request, section_id):
    section = get_object_or_404(HomeSection, pk=section_id)
    section.is_visible = not section.is_visible
    section.save(update_fields=['is_visible'])
    AuditLog.log("SECTION_VISIBILITY_TOGGLED", actor=request.user, details=f"Section '{section.name}' visibility set to {section.is_visible}", request=request)
    messages.success(request, f"Section '{section.name}' is now {'Visible' if section.is_visible else 'Hidden'}.")
    return redirect('dashboard:home_settings')


@admin_required
@csrf_exempt
def reorder_slides_ajax(request):
    """SortableJS AJAX endpoint to reorder slides dynamically via single bulk_update."""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            order_list = [int(i) for i in data.get('order', []) if str(i).isdigit()]
            if order_list:
                pos_map = {item_id: idx + 1 for idx, item_id in enumerate(order_list)}
                objs = list(HeroSlide.objects.filter(pk__in=order_list).only('id', 'order'))
                changed = []
                for obj in objs:
                    new_ord = pos_map.get(obj.pk)
                    if new_ord is not None and obj.order != new_ord:
                        obj.order = new_ord
                        changed.append(obj)
                if changed:
                    with transaction.atomic():
                        HeroSlide.objects.bulk_update(changed, ['order'])
                    AuditLog.log("SLIDES_REORDERED", actor=request.user, details="Reordered hero slides via drag & drop", request=request)
            return JsonResponse({'status': 'success', 'message': 'Slide sequence saved'})
        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
    return JsonResponse({'status': 'bad_request'}, status=405)


@admin_required
@csrf_exempt
def reorder_sections_ajax(request):
    """SortableJS AJAX endpoint to reorder sections dynamically via single bulk_update."""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            order_list = [int(i) for i in data.get('order', []) if str(i).isdigit()]
            if order_list:
                pos_map = {item_id: idx + 1 for idx, item_id in enumerate(order_list)}
                objs = list(HomeSection.objects.filter(pk__in=order_list).only('id', 'order'))
                changed = []
                for obj in objs:
                    new_ord = pos_map.get(obj.pk)
                    if new_ord is not None and obj.order != new_ord:
                        obj.order = new_ord
                        changed.append(obj)
                if changed:
                    with transaction.atomic():
                        HomeSection.objects.bulk_update(changed, ['order'])
                        transaction.on_commit(HomeSection.invalidate_visibility_cache)
                    AuditLog.log("SECTIONS_REORDERED", actor=request.user, details="Reordered homepage sections", request=request)
            return JsonResponse({'status': 'success', 'message': 'Section layout saved'})
        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
    return JsonResponse({'status': 'bad_request'}, status=405)


# ==========================================
# 4. SITE SETTINGS SINGLETON
# ==========================================
@admin_required
def site_settings_view(request):
    """Admin configuration for brand identity, contact info, SEO, and storage caps."""
    setting = SiteSetting.get_solo()

    if request.method == 'POST':
        from accounts.models import is_superuser_or_superadmin, user_can_edit
        if not is_superuser_or_superadmin(request.user) and not user_can_edit(request.user, 'general'):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied("Only Super Admins can modify global branding and system settings.")

        old_snapshot = {
            'site_name': setting.site_name,
            'tagline': setting.tagline,
            'primary_color': setting.primary_color,
            'secondary_color': setting.secondary_color,
            'heading_font': setting.heading_font,
            'body_font': setting.body_font,
            'contact_email': setting.contact_email,
            'contact_phone': setting.contact_phone,
            'contact_address': setting.contact_address,
            'map_embed_url': setting.map_embed_url,
            'facebook_url': setting.facebook_url,
            'twitter_url': setting.twitter_url,
            'instagram_url': setting.instagram_url,
            'linkedin_url': setting.linkedin_url,
            'youtube_url': setting.youtube_url,
            'footer_text': setting.footer_text,
            'seo_meta_title': setting.seo_meta_title,
            'seo_meta_description': setting.seo_meta_description,
            'google_analytics_id': setting.google_analytics_id,
            'donation_link': setting.donation_link,
            'maintenance_mode': setting.maintenance_mode,
            'registration_enabled': setting.registration_enabled,
            'allow_public_gallery_download': setting.allow_public_gallery_download,
            'keep_original_gallery_photos': setting.keep_original_gallery_photos,
            'allow_html_source_for_superadmin': setting.allow_html_source_for_superadmin,
            'max_image_upload_mb': setting.max_image_upload_mb,
            'max_video_upload_mb': setting.max_video_upload_mb,
            'session_idle_timeout_minutes': setting.session_idle_timeout_minutes,
        }
        old_vals = {
            'site_name': setting.site_name,
            'primary_color': setting.primary_color,
            'secondary_color': setting.secondary_color,
            'logo_light': setting.logo_light.name if setting.logo_light else '',
            'logo_dark': setting.logo_dark.name if setting.logo_dark else '',
            'favicon': setting.favicon.name if setting.favicon else '',
        }

        setting.site_name = request.POST.get('site_name', setting.site_name).strip()
        setting.tagline = request.POST.get('tagline', setting.tagline).strip()
        setting.primary_color = request.POST.get('primary_color', setting.primary_color).strip() or '#d97706'
        setting.secondary_color = request.POST.get('secondary_color', setting.secondary_color).strip() or '#059669'
        setting.heading_font = request.POST.get('heading_font', setting.heading_font).strip() or 'Poppins'
        setting.body_font = request.POST.get('body_font', setting.body_font).strip() or 'Inter'
        setting.contact_email = request.POST.get('contact_email', setting.contact_email).strip()
        setting.contact_phone = request.POST.get('contact_phone', setting.contact_phone).strip()
        setting.contact_address = request.POST.get('contact_address', setting.contact_address).strip()
        setting.map_embed_url = request.POST.get('map_embed_url', setting.map_embed_url).strip()
        setting.facebook_url = request.POST.get('facebook_url', setting.facebook_url).strip()
        setting.twitter_url = request.POST.get('twitter_url', setting.twitter_url).strip()
        setting.instagram_url = request.POST.get('instagram_url', setting.instagram_url).strip()
        setting.linkedin_url = request.POST.get('linkedin_url', setting.linkedin_url).strip()
        setting.youtube_url = request.POST.get('youtube_url', setting.youtube_url).strip()
        setting.footer_text = request.POST.get('footer_text', setting.footer_text).strip()
        setting.seo_meta_title = request.POST.get('seo_meta_title', setting.seo_meta_title).strip()
        setting.seo_meta_description = request.POST.get('seo_meta_description', setting.seo_meta_description).strip()
        setting.google_analytics_id = request.POST.get('google_analytics_id', setting.google_analytics_id).strip()
        setting.donation_link = request.POST.get('donation_link', setting.donation_link).strip()

        # Flags & Limits
        setting.maintenance_mode = request.POST.get('maintenance_mode') == 'on'
        setting.registration_enabled = request.POST.get('registration_enabled') == 'on'
        setting.allow_public_gallery_download = request.POST.get('allow_public_gallery_download') == 'on'
        if '_media_policy_present' in request.POST or 'keep_original_gallery_photos' in request.POST:
            setting.keep_original_gallery_photos = request.POST.get('keep_original_gallery_photos') == 'on'
        if 'allow_html_source_for_superadmin' in request.POST or 'site_name' in request.POST:
            setting.allow_html_source_for_superadmin = request.POST.get('allow_html_source_for_superadmin') == 'on'

        try:
            setting.max_image_upload_mb = int(request.POST.get('max_image_upload_mb', 25))
            setting.max_video_upload_mb = int(request.POST.get('max_video_upload_mb', 500))
        except ValueError:
            pass

        if request.user.is_superuser and 'session_idle_timeout_minutes' in request.POST:
            raw_timeout = request.POST.get('session_idle_timeout_minutes', '').strip()
            if raw_timeout == '':
                setting.session_idle_timeout_minutes = None
            else:
                try:
                    parsed_timeout = int(raw_timeout)
                    if 5 <= parsed_timeout <= 120:
                        setting.session_idle_timeout_minutes = parsed_timeout
                    else:
                        messages.error(request, 'Inactivity timeout must be between 5 and 120 minutes.')
                        return redirect('dashboard:site_settings')
                except ValueError:
                    messages.error(request, 'Enter a valid number of minutes (5–120) for inactivity timeout.')
                    return redirect('dashboard:site_settings')

        # Remove buttons for logos / favicon
        media_changed = False
        if request.POST.get('remove_logo_light') == '1' and setting.logo_light:
            setting.logo_light.delete(save=False)
            setting.logo_light = None
            media_changed = True
        if request.POST.get('remove_logo_dark') == '1' and setting.logo_dark:
            setting.logo_dark.delete(save=False)
            setting.logo_dark = None
            media_changed = True
        if request.POST.get('remove_favicon') == '1' and setting.favicon:
            setting.favicon.delete(save=False)
            setting.favicon = None
            media_changed = True

        from django.core.exceptions import ValidationError
        from core.branding import validate_and_optimize_logo

        try:
            if request.FILES.get('logo_light'):
                setting.logo_light = validate_and_optimize_logo(request.FILES.get('logo_light'), is_favicon=False)
                media_changed = True
            if request.FILES.get('logo_dark'):
                setting.logo_dark = validate_and_optimize_logo(request.FILES.get('logo_dark'), is_favicon=False)
                media_changed = True
            if request.FILES.get('favicon'):
                setting.favicon = validate_and_optimize_logo(request.FILES.get('favicon'), is_favicon=True)
                media_changed = True
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages))
            return redirect('dashboard:site_settings')

        changed_fields = [k for k, v in old_snapshot.items() if getattr(setting, k) != v]
        if not changed_fields and not media_changed:
            messages.info(request, "No changes detected in site settings.")
            return redirect('dashboard:site_settings')

        setting.save()
        new_vals = {
            'site_name': setting.site_name,
            'primary_color': setting.primary_color,
            'secondary_color': setting.secondary_color,
            'logo_light': setting.logo_light.name if setting.logo_light else '',
            'logo_dark': setting.logo_dark.name if setting.logo_dark else '',
            'favicon': setting.favicon.name if setting.favicon else '',
        }
        AuditLog.log(
            "SITE_SETTINGS_UPDATED",
            actor=request.user,
            target_model="SiteSetting",
            target_id=setting.pk,
            details="Updated global site branding, logos, and system settings",
            request=request,
            old_values=old_vals,
            new_values=new_vals,
        )
        messages.success(request, "Global site settings and brand logos updated successfully.")
        return redirect('dashboard:site_settings')

    context = {
        'page_title': 'Global Site Branding & System Settings',
        'setting': setting,
    }
    return render(request, 'dashboard/site_settings.html', context)


# ==========================================
# 5. CONTENT MANAGEMENT & PAGES
# ==========================================
@admin_required
def content_view(request):
    """Manage Static Pages (About, Programs, Terms, Privacy), News/Events, Stories, and FAQs."""
    from django.core.exceptions import ValidationError
    from core.models import TypedOption
    from core.sanitizer import sanitize_rich_text
    from core.taxonomy import (
        get_active_story_categories_ordered,
        get_suggestions_for_scope,
        normalize_typed_value,
    )
    from programs.models import Program

    pages = ContentPage.objects.all()
    news_items = NewsEvent.objects.order_by('-published_at')
    stories = Story.objects.select_related('category', 'program').order_by('-published_date')
    submissions = StorySubmission.objects.filter(status=StorySubmission.STATUS_PENDING)
    faqs = FAQ.objects.order_by('order')
    categories = get_active_story_categories_ordered(only_with_published_stories=False)
    programs = Program.objects.order_by('title')

    if request.method == 'POST':
        action = request.POST.get('action')

        # Edit Static Page
        if action == 'edit_page':
            page_id = request.POST.get('page_id')
            page = get_object_or_404(ContentPage, pk=page_id)
            page.title = request.POST.get('title', page.title).strip()
            page.content = sanitize_rich_text(request.POST.get('content', page.content))
            page.meta_description = request.POST.get('meta_description', page.meta_description).strip()
            page.save()
            AuditLog.log("PAGE_UPDATED", actor=request.user, target_model="ContentPage", target_id=page.pk, details=f"Updated page: {page.title}", request=request)
            messages.success(request, f"Page '{page.title}' updated successfully.")

        # Create News/Event
        elif action == 'create_news':
            title = request.POST.get('title', '').strip()
            raw_category = request.POST.get('category', 'News Chronicle')
            summary = request.POST.get('summary', '').strip()
            content = sanitize_rich_text(request.POST.get('content', ''))
            status = request.POST.get('status', 'published')
            cover_image = request.FILES.get('cover_image')
            if title and content:
                try:
                    category = normalize_typed_value(
                        TypedOption.SCOPE_NEWS_CATEGORY,
                        raw_category or 'News Chronicle',
                        field_label='News & Event Category',
                        max_length=100,
                        required=True,
                    )
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                    return redirect('dashboard:content')

                slug_base = slugify(title)[:60]
                slug = slug_base
                counter = 2
                while NewsEvent.objects.filter(slug=slug).exists():
                    slug = f"{slug_base}-{counter}"
                    counter += 1

                NewsEvent.objects.create(
                    title=title,
                    slug=slug,
                    category=category,
                    summary=summary,
                    content=content,
                    status=status,
                    cover_image=cover_image,
                )
                AuditLog.log("NEWS_EVENT_CREATED", actor=request.user, details=f"Published news/event: {title}", request=request)
                messages.success(request, f"Article '{title}' created.")

        # Add FAQ
        elif action == 'add_faq':
            q = request.POST.get('question', '').strip()
            a = sanitize_rich_text(request.POST.get('answer', ''))
            raw_cat = request.POST.get('category', 'General')
            if q and a:
                try:
                    cat = normalize_typed_value(
                        TypedOption.SCOPE_FAQ_CATEGORY,
                        raw_cat or 'General',
                        field_label='FAQ Category',
                        max_length=100,
                        required=True,
                    )
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                    return redirect('dashboard:content')
                FAQ.objects.create(question=q, answer=a, category=cat, order=faqs.count() + 1)
                messages.success(request, "New FAQ added.")

        return redirect('dashboard:content')

    context = {
        'page_title': 'Content & Story Publishing Center',
        'pages': pages,
        'news_items': news_items,
        'stories': stories,
        'submissions': submissions,
        'faqs': faqs,
        'categories': categories,
        'news_category_suggestions': get_suggestions_for_scope(TypedOption.SCOPE_NEWS_CATEGORY),
        'faq_category_suggestions': get_suggestions_for_scope(TypedOption.SCOPE_FAQ_CATEGORY),
        'programs': programs,
    }
    return render(request, 'dashboard/content.html', context)


# ==========================================
# 6. GALLERY & UNLIMITED MEDIA PIPELINE
# ==========================================
@admin_required
def gallery_view(request):
    """Gallery Overview: Albums index and quick media uploader."""
    from django.core.exceptions import ValidationError
    from django.db.models import Prefetch
    from core.models import TypedOption
    from core.taxonomy import get_suggestions_for_scope, normalize_typed_value
    from gallery.tasks import enqueue_model_image_variants

    albums = (
        Album.objects.annotate(visible_media_count=Count('items', filter=Q(items__is_hidden=False)))
        .prefetch_related(
            Prefetch(
                'items',
                queryset=MediaItem.objects.filter(is_hidden=False, media_type=MediaItem.TYPE_PHOTO).order_by('order', 'id'),
            )
        )
        .order_by('order', '-date')
    )

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'create_album':
            title = request.POST.get('title', '').strip()
            date = request.POST.get('date') or timezone.now().date()
            location = request.POST.get('location', 'Kisii, Kenya').strip()
            raw_category = request.POST.get('category', 'Community Chronicles')
            description = request.POST.get('description', '').strip()
            visibility = request.POST.get('visibility', Album.VISIBILITY_PUBLIC)
            cover = request.FILES.get('cover_image')
            direct_cover_key = None
            if not cover:
                from core.storage_utils import consume_direct_upload_for_field
                try:
                    direct_cover_key = consume_direct_upload_for_field(request, 'cover_image', allowed_prefixes=('gallery/covers/',))
                except ValidationError as exc:
                    messages.error(request, ' '.join(exc.messages))
                    return redirect('dashboard:gallery')

            if title:
                try:
                    category = normalize_typed_value(
                        TypedOption.SCOPE_GALLERY_CATEGORY,
                        raw_category or 'Community Chronicles',
                        field_label='Gallery Album Category',
                        max_length=100,
                        required=True,
                    )
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                    return redirect('dashboard:gallery')

                slug_base = slugify(title)[:60]
                slug = slug_base
                counter = 2
                while Album.objects.filter(slug=slug).exists():
                    slug = f"{slug_base}-{counter}"
                    counter += 1

                album = Album.objects.create(
                    title=title,
                    slug=slug,
                    category=category,
                    date=date,
                    location=location,
                    description=description,
                    visibility=visibility,
                    cover_image=cover or direct_cover_key,
                    order=Album.objects.count() + 1,
                )
                if album.cover_image:
                    enqueue_model_image_variants('gallery', 'Album', album.pk)
                AuditLog.log("ALBUM_CREATED", actor=request.user, details=f"Created album: {title} ({category})", request=request)
                messages.success(request, f"Album '{title}' created successfully.")
                return redirect('dashboard:album_manage', album_id=album.id)

    context = {
        'page_title': 'High-Definition Gallery & Sessions Management',
        'albums': albums,
        'gallery_category_suggestions': get_suggestions_for_scope(TypedOption.SCOPE_GALLERY_CATEGORY),
        'total_media_count': MediaItem.objects.count(),
    }
    return render(request, 'dashboard/gallery.html', context)


@admin_required
def album_manage_view(request, album_id):
    """Detailed album media manager with queued AJAX uploader, pagination, and bulk actions."""
    album = get_object_or_404(Album, pk=album_id)
    media_items_qs = album.items.order_by('order', 'id')
    all_albums = Album.objects.exclude(pk=album.pk)

    if request.method == 'POST':
        action = request.POST.get('action')
        selected_ids = request.POST.getlist('selected_items')

        # Add External Video URL
        if action == 'add_external_video':
            video_url = request.POST.get('video_url', '').strip()
            caption = request.POST.get('caption', '').strip()
            if video_url:
                process_external_video(video_url, album, caption=caption)
                AuditLog.log("EXTERNAL_VIDEO_ATTACHED", actor=request.user, details=f"Attached video to album {album.title}", request=request)
                messages.success(request, "External video added to album.")

        # Bulk Delete Media
        elif action == 'bulk_delete' and selected_ids:
            count = MediaItem.objects.filter(pk__in=selected_ids, album=album).delete()[0]
            AuditLog.log("MEDIA_BULK_DELETED", actor=request.user, details=f"Deleted {count} media item(s) from {album.title}", request=request)
            messages.warning(request, f"{count} media items removed.")

        # Bulk Move Media to another Album
        elif action == 'bulk_move' and selected_ids:
            target_album_id = request.POST.get('target_album_id')
            target_album = get_object_or_404(Album, pk=target_album_id)
            updated = MediaItem.objects.filter(pk__in=selected_ids, album=album).update(album=target_album)
            AuditLog.log("MEDIA_BULK_MOVED", actor=request.user, details=f"Moved {updated} items to {target_album.title}", request=request)
            messages.success(request, f"{updated} item(s) moved to '{target_album.title}'.")

        # Set Album Cover
        elif action == 'set_cover':
            item_id = request.POST.get('item_id')
            item = get_object_or_404(MediaItem, pk=item_id, album=album)
            if item.medium_file or item.thumbnail_file or item.original_file:
                album.cover_image = item.medium_file or item.thumbnail_file or item.original_file
                album.cover_thumb = item.thumbnail_file or item.medium_file
                album.save(update_fields=['cover_image', 'cover_thumb'])
                messages.success(request, "Album cover updated successfully.")

        return redirect('dashboard:album_manage', album_id=album.id)

    paginator = Paginator(media_items_qs, 60)
    page_obj = paginator.get_page(request.GET.get('page'))
    failed_media_items = list(
        album.items.filter(processing_status=MediaItem.PROC_FAILED).only('id', 'caption', 'processing_error')[:20]
    )

    from core.models import TypedOption
    from core.taxonomy import get_suggestions_for_scope
    context = {
        'page_title': f'Manage Media: {album.title}',
        'album': album,
        'media_items': page_obj.object_list,
        'page_obj': page_obj,
        'is_paginated': page_obj.has_other_pages(),
        'media_total_count': paginator.count,
        'failed_media_items': failed_media_items,
        'all_albums': all_albums,
        'gallery_category_suggestions': get_suggestions_for_scope(TypedOption.SCOPE_GALLERY_CATEGORY),
    }
    return render(request, 'dashboard/album_manage.html', context)


@admin_required
def s3_presign_upload_view(request):
    """
    Issue a short-lived S3/R2 presigned PUT URL so browsers upload photos, videos,
    and large PDFs directly to object storage without hitting Vercel's 4.5 MB limit.
    """
    if request.method != 'POST':
        return JsonResponse({'status': 'bad_request', 'message': 'POST required.'}, status=405)

    from django.core.exceptions import ValidationError
    from core.storage_utils import create_presigned_put_upload, is_s3_configured

    if not is_s3_configured():
        return JsonResponse(
            {'status': 'disabled', 'message': 'Direct S3 upload is only active when USE_S3_MEDIA=True.'},
            status=400,
        )

    try:
        payload = json.loads(request.body.decode('utf-8')) if request.body else request.POST.dict()
    except (ValueError, UnicodeDecodeError):
        payload = request.POST.dict()

    purpose = str(payload.get('purpose') or 'general_media').strip()
    filename = str(payload.get('filename') or '').strip()
    content_type = str(payload.get('content_type') or '').strip()
    file_size = payload.get('file_size') or 0

    try:
        signed = create_presigned_put_upload(
            purpose=purpose,
            filename=filename,
            content_type=content_type,
            file_size=file_size,
        )
        return JsonResponse({'status': 'success', **signed})
    except ValidationError as exc:
        return JsonResponse({'status': 'error', 'message': ' '.join(exc.messages)}, status=400)
    except Exception as exc:
        return JsonResponse({'status': 'error', 'message': f'Could not prepare direct upload: {exc}'}, status=500)


@admin_required
def gallery_register_direct_upload_view(request, album_id):
    """
    Confirm a browser-to-S3 direct upload for a gallery Album without passing binary bytes
    through Django, creating the MediaItem and triggering variant generation cleanly.
    """
    if request.method != 'POST':
        return JsonResponse({'status': 'bad_request'}, status=405)

    from django.core.exceptions import ValidationError
    from core.storage_utils import verify_uploaded_s3_key
    from gallery.services import invalidate_storage_stats_cache
    from gallery.tasks import enqueue_media_variants

    album = get_object_or_404(Album, pk=album_id)
    try:
        payload = json.loads(request.body.decode('utf-8')) if request.body else request.POST.dict()
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'status': 'error', 'message': 'Invalid JSON payload.'}, status=400)

    raw_key = str(payload.get('key') or '').strip()
    caption = str(payload.get('caption') or '').strip()[:300]
    media_type = str(payload.get('media_type') or MediaItem.TYPE_PHOTO).strip().lower()
    if media_type not in (MediaItem.TYPE_PHOTO, MediaItem.TYPE_VIDEO):
        media_type = MediaItem.TYPE_PHOTO

    allowed_prefixes = ('gallery/videos/',) if media_type == MediaItem.TYPE_VIDEO else ('gallery/originals/',)
    try:
        clean_key, storage_size = verify_uploaded_s3_key(raw_key, allowed_prefixes=allowed_prefixes)
    except ValidationError as exc:
        return JsonResponse({'status': 'error', 'message': ' '.join(exc.messages)}, status=400)

    try:
        reported_size = int(payload.get('file_size') or 0)
    except (TypeError, ValueError):
        reported_size = 0
    file_size = storage_size or reported_size

    if media_type == MediaItem.TYPE_VIDEO:
        item = MediaItem.objects.create(
            album=album,
            media_type=MediaItem.TYPE_VIDEO,
            processing_status=MediaItem.PROC_READY,
            video_file=clean_key,
            caption=caption,
            file_size=file_size,
        )
    else:
        # On serverless without Celery, keep variant generation safe for huge RAW photos (>12 MB)
        skip_heavy_lambda_resize = (
            bool(getattr(settings, 'IS_VERCEL', False))
            and not bool(getattr(settings, 'CELERY_BROKER_URL', ''))
            and file_size > 12 * 1024 * 1024
        )
        item = MediaItem.objects.create(
            album=album,
            media_type=MediaItem.TYPE_PHOTO,
            processing_status=MediaItem.PROC_READY if skip_heavy_lambda_resize else MediaItem.PROC_PROCESSING,
            original_file=clean_key,
            caption=caption,
            file_size=file_size,
        )
        if not skip_heavy_lambda_resize:
            enqueue_media_variants(item.pk)
            item.refresh_from_db()

    invalidate_storage_stats_cache()
    return JsonResponse({
        'status': 'success',
        'id': item.id,
        'caption': item.caption,
        'thumbnail_url': item.thumbnail_url,
        'media_type': item.media_type,
        'processing_status': item.processing_status,
        'processing_error': item.processing_error,
        'width': item.width,
        'height': item.height,
        'size': item.formatted_size,
    })


@admin_required
@csrf_exempt
def gallery_upload_ajax(request, album_id):
    """
    Queued AJAX multi-file upload endpoint.
    Streams uploads directly to disk without whole-file RAM buffering and builds
    sharp responsive variants (Large 2400px, Medium 1200px, Thumb 450px) asynchronously.
    """
    if request.method != 'POST':
        return JsonResponse({'status': 'bad_request'}, status=405)

    album = get_object_or_404(Album, pk=album_id)
    uploaded_file = request.FILES.get('file')

    if not uploaded_file:
        return JsonResponse({'status': 'error', 'message': 'No file uploaded.'}, status=400)

    # Validate file type and size limit
    is_valid, err_msg, media_type = validate_file_for_upload(uploaded_file)
    if not is_valid:
        return JsonResponse({'status': 'error', 'message': err_msg}, status=400)

    try:
        from django.core.exceptions import ValidationError
        if media_type == MediaItem.TYPE_PHOTO:
            item = process_uploaded_image(uploaded_file, album)
        else:
            item = process_uploaded_video(uploaded_file, album)

        return JsonResponse({
            'status': 'success',
            'id': item.id,
            'caption': item.caption,
            'thumbnail_url': item.thumbnail_url,
            'media_type': item.media_type,
            'processing_status': item.processing_status,
            'processing_error': item.processing_error,
            'width': item.width,
            'height': item.height,
            'size': item.formatted_size,
        })
    except ValidationError as exc:
        return JsonResponse({'status': 'error', 'message': ' '.join(exc.messages)}, status=400)
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': f'Upload failed: {str(e)}'}, status=500)


@admin_required
def album_media_status_ajax(request, album_id):
    """Lightweight status poll endpoint for newly uploaded MediaItems processing in the background."""
    raw_ids = request.GET.get('ids', '').strip()
    ids = [int(x) for x in raw_ids.split(',') if x.strip().isdigit()][:100]
    qs = MediaItem.objects.filter(album_id=album_id)
    if ids:
        qs = qs.filter(pk__in=ids)
    else:
        qs = qs.filter(processing_status__in=[MediaItem.PROC_PROCESSING, MediaItem.PROC_FAILED])[:50]

    payload = [
        {
            'id': it.pk,
            'processing_status': it.processing_status,
            'processing_error': it.processing_error,
            'thumbnail_url': it.thumbnail_url,
            'size': it.formatted_size,
        }
        for it in qs
    ]
    return JsonResponse({'status': 'success', 'items': payload})


@admin_required
@csrf_exempt
def reorder_media_ajax(request):
    """SortableJS AJAX endpoint to reorder media items within an album via single bulk_update."""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            order_list = [int(i) for i in data.get('order', []) if str(i).isdigit()]
            if order_list:
                pos_map = {item_id: idx + 1 for idx, item_id in enumerate(order_list)}
                objs = list(MediaItem.objects.filter(pk__in=order_list).only('id', 'order'))
                changed = []
                for obj in objs:
                    new_ord = pos_map.get(obj.pk)
                    if new_ord is not None and obj.order != new_ord:
                        obj.order = new_ord
                        changed.append(obj)
                if changed:
                    with transaction.atomic():
                        MediaItem.objects.bulk_update(changed, ['order'])
            return JsonResponse({'status': 'success', 'message': 'Media arrangement saved'})
        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
    return JsonResponse({'status': 'bad_request'}, status=405)


# ==========================================
# 7. COMMUNICATIONS: MAILER & INBOX
# ==========================================
@admin_required
def mailer_view(request):
    """Email Engine: Gateway configuration, diagnostic connection tester, broadcasts, templates, and delivery logs."""
    config = EmailConfiguration.get_solo()
    templates = EmailTemplate.objects.all().order_by('name')
    if not templates.exists():
        EmailTemplate.seed_default_templates()
        templates = EmailTemplate.objects.all().order_by('name')

    subscribers = NewsletterSubscriber.objects.order_by('-subscribed_at')

    # Query logs with search and filter
    log_query = request.GET.get('log_q', '').strip()
    status_filter = request.GET.get('status_filter', '').strip()
    logs_qs = EmailLog.objects.select_related('sent_by').order_by('-sent_at')
    if log_query:
        logs_qs = logs_qs.filter(Q(recipient__icontains=log_query) | Q(subject__icontains=log_query) | Q(error_message__icontains=log_query))
    if status_filter:
        logs_qs = logs_qs.filter(status=status_filter)

    logs_paginator = Paginator(logs_qs, 25)
    logs_page = logs_paginator.get_page(request.GET.get('page'))

    if request.method == 'POST':
        action = request.POST.get('action')

        # 1. Update SMTP Gateway Configuration
        if action == 'save_smtp_config':
            config.host = request.POST.get('host', '').strip()
            try:
                config.port = int(request.POST.get('port', 587))
            except ValueError:
                config.port = 587
            config.username = request.POST.get('username', '').strip()
            new_password = request.POST.get('password', '').strip()
            if new_password:
                config.set_password(new_password)

            sec_mode = request.POST.get('security_mode', 'tls')
            config.use_tls = (sec_mode == 'tls')
            config.use_ssl = (sec_mode == 'ssl')
            config.from_name = request.POST.get('from_name', 'Beacons of Hope').strip()
            config.from_email = request.POST.get('from_email', '').strip()
            config.reply_to = request.POST.get('reply_to', '').strip()
            try:
                config.timeout = int(request.POST.get('timeout', 10))
            except ValueError:
                config.timeout = 10
            config.is_active = (request.POST.get('is_active') == 'on')
            config.save()

            AuditLog.log("SMTP_GATEWAY_CONFIGURED", actor=request.user, details=f"Configured SMTP: {config.host}:{config.port} ({config.from_email})", request=request)
            messages.success(request, "SMTP Gateway settings saved successfully. Changes take effect immediately without server restart.")
            return redirect('dashboard:mailer')

        # 2. Dispatch Broadcast Email
        elif action == 'send_broadcast':
            recipient_type = request.POST.get('recipient_type')
            subject = request.POST.get('subject', '').strip()
            body_html = request.POST.get('body', '').strip()
            single_email = request.POST.get('single_email', '').strip()
            role_filter = request.POST.get('role_filter', '').strip()

            targets = []
            if recipient_type == 'single' and single_email:
                targets = [single_email]
            elif recipient_type == 'all_approved':
                targets = list(User.objects.filter(profile__status=Profile.STATUS_APPROVED).exclude(email='').values_list('email', flat=True).distinct())
            elif recipient_type == 'all_staff':
                targets = list(User.objects.filter(is_staff=True).exclude(email='').values_list('email', flat=True).distinct())
            elif recipient_type == 'role' and role_filter:
                targets = list(User.objects.filter(profile__role=role_filter, profile__status=Profile.STATUS_APPROVED).exclude(email='').values_list('email', flat=True).distinct())
            elif recipient_type == 'newsletter':
                targets = list(NewsletterSubscriber.objects.filter(is_active=True).values_list('email', flat=True).distinct())

            if not targets:
                messages.error(request, "No valid recipient email addresses found for the selected audience.")
                return redirect('dashboard:mailer')

            attachments = request.FILES.getlist('attachments')
            prepared_attachments = []
            for att in attachments:
                prepared_attachments.append((att.name, att.read(), att.content_type))

            # Dispatch via thread pool executor
            send_broadcast_email(
                subject=subject,
                raw_html_content=body_html,
                recipients=targets,
                attachments=prepared_attachments,
                sender_user=request.user,
                is_announcement=True,
            )

            AuditLog.log("EMAIL_BROADCAST_DISPATCHED", actor=request.user, details=f"Broadcast '{subject}' queued for {len(targets)} recipient(s)", request=request)
            messages.success(request, f"Email broadcast '{subject}' queued in background for {len(targets)} recipient(s). Check delivery logs below for live status.")
            return redirect('dashboard:mailer')

    context = {
        'page_title': 'Email Engine & Communications Hub',
        'smtp_config': config,
        'templates': templates,
        'logs_page': logs_page,
        'logs': logs_page.object_list,
        'subscribers': subscribers[:50],
        'subscribers_count': subscribers.count(),
        'email_backend': settings.EMAIL_BACKEND,
        'log_query': log_query,
        'status_filter': status_filter,
    }
    return render(request, 'dashboard/mailer.html', context)


@admin_required
def test_smtp_connection_view(request):
    """Interactive SMTP connection verification with diagnostics."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=405)

    recipient = request.POST.get('test_recipient', '').strip()
    if not recipient:
        return JsonResponse({'status': 'error', 'message': 'Test recipient email is required.'}, status=400)

    config = EmailConfiguration.get_solo()
    ok, diag = config.test_smtp_connection(recipient)
    AuditLog.log("SMTP_TEST_EXECUTED", actor=request.user, details=f"Test email to {recipient}: {'Passed' if ok else 'Failed'}", request=request)

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax'):
        return JsonResponse({'status': 'success' if ok else 'error', 'message': diag})

    if ok:
        messages.success(request, diag)
    else:
        messages.error(request, diag)
    return redirect('dashboard:mailer')


@admin_required
def resend_failed_email_view(request, log_id):
    """Re-queues a failed transmission from the audit logs."""
    log = get_object_or_404(EmailLog, pk=log_id)
    log.resend_count += 1
    log.status = EmailLog.STATUS_PENDING
    log.save(update_fields=['resend_count', 'status'])

    submit_background_email_task(
        _deliver_email_worker,
        recipient=log.recipient,
        subject=log.subject,
        html_body=log.body_content,
        text_body="",
        attachments=None,
        sender_user=request.user,
    )
    AuditLog.log("EMAIL_RESENT", actor=request.user, details=f"Re-dispatched failed email to {log.recipient} (Attempt {log.resend_count})", request=request)
    messages.info(request, f"Re-dispatch queued for {log.recipient}.")
    return redirect('dashboard:mailer')


@admin_required
def edit_email_template_view(request, template_id):
    """Edits subject and HTML body of a system email template."""
    tmpl = get_object_or_404(EmailTemplate, pk=template_id)
    if request.method == 'POST':
        tmpl.subject = request.POST.get('subject', '').strip()
        tmpl.body_html = request.POST.get('body_html', '').strip()
        tmpl.body_text = request.POST.get('body_text', '').strip()
        tmpl.save()
        AuditLog.log("EMAIL_TEMPLATE_MODIFIED", actor=request.user, details=f"Modified email template '{tmpl.template_key}'", request=request)
        messages.success(request, f"Email template '{tmpl.name}' updated.")
    return redirect('dashboard:mailer')


@admin_required
def preview_email_template_view(request, template_id):
    """Renders live branded preview of an email template with administrator preview values."""
    tmpl = get_object_or_404(EmailTemplate, pk=template_id)
    site_cfg = SiteSetting.get_solo()
    preview_context = {
        'name': request.user.first_name or request.user.username,
        'username': request.user.username,
        'reset_link': request.build_absolute_uri('/accounts/password-reset/'),
        'site_name': site_cfg.site_name or 'Beacons of Hope',
        'role': 'Volunteer Mentor',
        'reason': 'Additional verification requested by administrator.',
        'amount': 'KES 2,500.00',
        'reference': 'MPESA-PREVIEW01',
        'receipt_number': 'RCT-2026-00001',
        'mpesa_receipt': 'PENDING',
        'payment_method': 'M-Pesa (Safaricom)',
        'receipt_url': request.build_absolute_uri('/donations/donate/'),
    }
    subj, raw_html, text = tmpl.render_content(preview_context)
    branded = render_branded_email(subj, raw_html, preview_context)
    return HttpResponse(branded, content_type='text/html')


@admin_required
def toggle_subscriber_view(request, sub_id):
    """Activate or pause a newsletter subscriber."""
    sub = get_object_or_404(NewsletterSubscriber, pk=sub_id)
    sub.is_active = not sub.is_active
    sub.save(update_fields=['is_active'])
    status_str = "activated" if sub.is_active else "paused"
    messages.info(request, f"Subscriber {sub.email} {status_str}.")
    return redirect('dashboard:mailer')


@admin_required
def delete_subscriber_view(request, sub_id):
    """Remove a subscriber from the newsletter directory."""
    sub = get_object_or_404(NewsletterSubscriber, pk=sub_id)
    email = sub.email
    sub.delete()
    messages.warning(request, f"Subscriber {email} removed.")
    return redirect('dashboard:mailer')


@admin_required
def export_subscribers_csv(request):
    """Export all newsletter subscribers to CSV."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="beacons_subscribers.csv"'
    writer = csv.writer(response)
    writer.writerow(['ID', 'Email', 'Name', 'Status', 'Subscribed At', 'IP Address'])
    for s in NewsletterSubscriber.objects.all().order_by('-subscribed_at'):
        writer.writerow([s.id, s.email, s.name, 'Active' if s.is_active else 'Paused', s.subscribed_at.strftime('%Y-%m-%d %H:%M'), s.ip_address or ''])
    return response


@admin_required
def export_email_logs_csv(request):
    """Export delivery logs to CSV."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="beacons_email_logs.csv"'
    writer = csv.writer(response)
    writer.writerow(['ID', 'Recipient', 'Subject', 'Status', 'Sent By', 'Sent At', 'Error'])
    for log in EmailLog.objects.select_related('sent_by').order_by('-sent_at'):
        writer.writerow([log.id, log.recipient, log.subject, log.status, log.sent_by.username if log.sent_by else 'System', log.sent_at.strftime('%Y-%m-%d %H:%M'), log.error_message])
    return response


@admin_required
def notifications_view(request):
    """Inbound contact messages and administrative broadcast command center."""
    inbox_filter = request.GET.get('inbox_filter', 'active')
    if inbox_filter == 'archived':
        messages_list = ContactMessage.objects.filter(is_archived=True).order_by('-created_at')
    elif inbox_filter == 'unread':
        messages_list = ContactMessage.objects.filter(is_read=False, is_archived=False).order_by('-created_at')
    else:
        messages_list = ContactMessage.objects.filter(is_archived=False).order_by('-created_at')

    notifications = Notification.objects.order_by('-created_at')[:40]

    # Selected message reader
    msg_id = request.GET.get('msg')
    selected_message = None
    if msg_id:
        selected_message = ContactMessage.objects.filter(pk=msg_id).first()
        if selected_message and not selected_message.is_read:
            selected_message.is_read = True
            selected_message.save(update_fields=['is_read'])

    if request.method == 'POST':
        action = request.POST.get('action')

        # 1. Admin In-App Broadcast
        if action == 'send_broadcast':
            title = request.POST.get('title', '').strip()
            message_text = request.POST.get('message', '').strip()
            link_url = request.POST.get('link_url', '').strip()
            target_role = request.POST.get('target_role', '').strip()
            notification_type = request.POST.get('notification_type', Notification.TYPE_INFO)
            also_email = (request.POST.get('also_email') == 'on')

            if title and message_text:
                Notification.broadcast(
                    title=title,
                    message=message_text,
                    link_url=link_url,
                    target_role=target_role,
                    notification_type=notification_type,
                )

                if also_email:
                    recip_qs = User.objects.filter(profile__status=Profile.STATUS_APPROVED).exclude(email='')
                    if target_role:
                        recip_qs = recip_qs.filter(profile__role=target_role)
                    emails = list(recip_qs.values_list('email', flat=True).distinct())
                    if emails:
                        send_broadcast_email(
                            subject=f"[{notification_type.upper()}] {title}",
                            raw_html_content=f"<p>{message_text}</p>",
                            recipients=emails,
                            sender_user=request.user,
                            is_announcement=True,
                        )

                AuditLog.log("BROADCAST_ANNOUNCED", actor=request.user, details=f"Broadcast '{title}' (Role: {target_role or 'All'})", request=request)
                messages.success(request, f"Broadcast notification '{title}' published successfully.")
            return redirect('dashboard:notifications')

        # 2. Reply via Email to Inbound Contact
        elif action == 'reply_inquiry':
            contact_id = request.POST.get('contact_id')
            reply_subject = request.POST.get('reply_subject', '').strip()
            reply_text = request.POST.get('reply_text', '').strip()
            c_msg = get_object_or_404(ContactMessage, pk=contact_id)

            if reply_text and c_msg.email:
                c_msg.replied_at = timezone.now()
                c_msg.replied_message = reply_text
                c_msg.is_read = True
                c_msg.save(update_fields=['replied_at', 'replied_message', 'is_read'])

                branded_body = render_branded_email(
                    subject=reply_subject or f"Re: {c_msg.subject}",
                    content_html=f"""
                    <p>Dear {c_msg.name},</p>
                    <p>{reply_text.replace(chr(10), '<br>')}</p>
                    <hr style="border:none;border-top:1px solid #e2e8f0;margin:20px 0;">
                    <p style="font-size:12px;color:#64748b;">
                        <strong>In response to your inquiry:</strong><br>
                        <em>"{c_msg.message}"</em>
                    </p>
                    """,
                )

                submit_background_email_task(
                    _deliver_email_worker,
                    recipient=c_msg.email,
                    subject=reply_subject or f"Re: {c_msg.subject}",
                    html_body=branded_body,
                    text_body=reply_text,
                    attachments=None,
                    sender_user=request.user,
                )

                AuditLog.log("INQUIRY_REPLIED", actor=request.user, details=f"Replied to contact message from {c_msg.email}", request=request)
                messages.success(request, f"Reply dispatched to {c_msg.email}.")
            return redirect(f"/dashboard/notifications/?msg={c_msg.id}")

        # 3. Archive / Unarchive Contact Message
        elif action == 'toggle_archive':
            contact_id = request.POST.get('contact_id')
            c_msg = get_object_or_404(ContactMessage, pk=contact_id)
            c_msg.is_archived = not c_msg.is_archived
            c_msg.save(update_fields=['is_archived'])
            status_text = "archived" if c_msg.is_archived else "restored to active inbox"
            messages.info(request, f"Message {status_text}.")
            return redirect('dashboard:notifications')

        # 4. Mark all alerts read
        elif action == 'mark_all_read':
            Notification.objects.filter(is_read=False).update(is_read=True)
            messages.info(request, "All administrative alert notifications marked as read.")
            return redirect('dashboard:notifications')

        # 5. Delete Message
        elif action == 'delete_message':
            del_id = request.POST.get('message_id')
            ContactMessage.objects.filter(pk=del_id).delete()
            messages.warning(request, "Contact inquiry deleted.")
            return redirect('dashboard:notifications')

    context = {
        'page_title': 'Inbound Messages & Alert Notifications',
        'messages_list': messages_list,
        'notifications': notifications,
        'selected_message': selected_message,
        'unread_count': ContactMessage.objects.filter(is_read=False, is_archived=False).count(),
        'inbox_filter': inbox_filter,
    }
    return render(request, 'dashboard/notifications.html', context)


# ==========================================
# 8. AUDIT LOG & SYSTEM BACKUPS
# ==========================================
@admin_required
def audit_view(request):
    """System-wide audit trail with actor, action, and date filters."""
    from .superadmin_views import _filtered_audit_queryset

    query = request.GET.get('q', '').strip()
    action_filter = request.GET.get('action_type', '').strip()
    actor_filter = request.GET.get('actor', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()

    logs_qs = _filtered_audit_queryset(request)

    paginator = Paginator(logs_qs, 30)
    page_obj = paginator.get_page(request.GET.get('page'))

    distinct_actions = AuditLog.objects.values_list('action', flat=True).distinct()
    actors = User.objects.filter(audit_logs__isnull=False).distinct().order_by('username')

    context = {
        'page_title': 'System Audit Trail & Security Logs',
        'page_obj': page_obj,
        'logs': page_obj.object_list,
        'query': query,
        'action_filter': action_filter,
        'actor_filter': actor_filter,
        'date_from': date_from,
        'date_to': date_to,
        'distinct_actions': distinct_actions,
        'actors': actors,
    }
    return render(request, 'dashboard/audit.html', context)


@admin_required
def backups_view(request):
    """Storage diagnostics and single-click database JSON export."""
    db_cfg = settings.DATABASES.get('default', {})
    db_path = str(db_cfg.get('NAME', '') or '')
    is_sqlite = 'sqlite3' in str(db_cfg.get('ENGINE', ''))
    db_size = os.path.getsize(db_path) if (is_sqlite and db_path and os.path.isfile(db_path)) else 0
    media_size = 0 if getattr(settings, 'USE_S3_MEDIA', False) else _get_dir_size(settings.MEDIA_ROOT)
    cache_dir = getattr(settings, 'CACHES', {}).get('default', {}).get('LOCATION', '')
    cache_size = _get_dir_size(str(cache_dir)) if cache_dir and os.path.isdir(str(cache_dir)) else 0

    if request.method == 'POST' and request.POST.get('action') == 'export_db':
        if not request.user.is_superuser:
            return HttpResponseForbidden("Only Super Admins can export system database snapshots.")

        from io import StringIO
        out = StringIO()
        call_command('dumpdata', '--natural-foreign', '--natural-primary', exclude=['contenttypes', 'auth.permission'], stdout=out)
        response = HttpResponse(out.getvalue(), content_type='application/json')
        timestamp_str = timezone.now().strftime('%Y%m%d_%H%M%S')
        response['Content-Disposition'] = f'attachment; filename="beacons_db_backup_{timestamp_str}.json"'
        AuditLog.log("DATABASE_SNAPSHOT_EXPORTED", actor=request.user, details="Downloaded full JSON database snapshot", request=request)
        return response

    context = {
        'page_title': 'System Storage & Database Snapshots',
        'db_size_str': _format_bytes(db_size),
        'media_size_str': _format_bytes(media_size),
        'cache_size_str': _format_bytes(cache_size),
        'total_size_str': _format_bytes(db_size + media_size + cache_size),
    }
    return render(request, 'dashboard/backups.html', context)


@admin_required
def integrations_view(request):
    """
    Encrypted gateway integration configuration for Safaricom M-Pesa Daraja,
    PayPal Orders v2 & Subscriptions, Africa's Talking SMS, Bank Wire,
    and Legal Receipt Metadata. Secrets are saved with Fernet and never shown back.
    """
    from donations.models import PaymentIntegrationConfig, PaymentWebhookLog

    config = PaymentIntegrationConfig.get_solo()
    callback_token = config.get_or_create_callback_token()
    base_url = config.get_callback_base_url(request=request)

    if request.method == 'POST':
        # M-Pesa Daraja
        config.mpesa_enabled = request.POST.get('mpesa_enabled') == 'on'
        env_choice = request.POST.get('mpesa_environment', config.ENV_SANDBOX)
        if env_choice in dict(config.ENV_CHOICES):
            config.mpesa_environment = env_choice
        tx_choice = request.POST.get('mpesa_transaction_type', config.TX_PAYBILL)
        if tx_choice in dict(config.TX_TYPE_CHOICES):
            config.mpesa_transaction_type = tx_choice

        config.mpesa_shortcode = request.POST.get('mpesa_shortcode', '').strip()
        config.mpesa_store_number = request.POST.get('mpesa_store_number', '').strip()
        config.mpesa_callback_base_url = request.POST.get('mpesa_callback_base_url', '').strip()
        config.mpesa_account_ref_prefix = (request.POST.get('mpesa_account_ref_prefix', 'BOHN').strip() or 'BOHN')[:10]
        config.mpesa_callback_allowed_ips = request.POST.get('mpesa_callback_allowed_ips', '').strip()

        try:
            config.mpesa_min_kes_amount = max(1, int(request.POST.get('mpesa_min_kes_amount', 10)))
            config.mpesa_pending_timeout_minutes = max(2, int(request.POST.get('mpesa_pending_timeout_minutes', 15)))
            config.max_attempts_per_hour_per_ip = max(1, int(request.POST.get('max_attempts_per_hour_per_ip', 12)))
        except (TypeError, ValueError):
            messages.warning(request, 'Invalid integer threshold ignored.')

        # Write secrets ONLY when non-empty input was submitted
        if request.POST.get('mpesa_consumer_key', '').strip():
            config.set_mpesa_consumer_key(request.POST['mpesa_consumer_key'])
        if request.POST.get('mpesa_consumer_secret', '').strip():
            config.set_mpesa_consumer_secret(request.POST['mpesa_consumer_secret'])
        if request.POST.get('mpesa_passkey', '').strip():
            config.set_mpesa_passkey(request.POST['mpesa_passkey'])
        if request.POST.get('mpesa_callback_token', '').strip():
            config.set_mpesa_callback_token(request.POST['mpesa_callback_token'])

        # Optional manual M-Pesa & Bank Wire display
        config.manual_paybill_number = request.POST.get('manual_paybill_number', '').strip()
        config.manual_paybill_account = request.POST.get('manual_paybill_account', '').strip()
        config.manual_till_number = request.POST.get('manual_till_number', '').strip()

        config.bank_enabled = request.POST.get('bank_enabled') == 'on'
        config.bank_name = request.POST.get('bank_name', '').strip()
        config.bank_branch = request.POST.get('bank_branch', '').strip()
        config.bank_account_name = request.POST.get('bank_account_name', '').strip()
        config.bank_account_number = request.POST.get('bank_account_number', '').strip()
        config.bank_swift_code = request.POST.get('bank_swift_code', '').strip()

        # Card Payments Coming-Soon Display Toggle
        config.show_card_coming_soon = request.POST.get('show_card_coming_soon') == 'on'

        # PayPal (Superuser-only to prevent non-superusers from viewing or modifying PayPal secrets)
        if request.user.is_superuser and request.POST.get('paypal_panel_present') == '1':
            from donations.models import _clean_mpesa_setting
            config.paypal_enabled = request.POST.get('paypal_enabled') == 'on'
            pp_env = _clean_mpesa_setting(request.POST.get('paypal_environment', config.PAYPAL_SANDBOX)).lower()
            if pp_env in dict(config.PAYPAL_ENV_CHOICES):
                config.paypal_environment = pp_env
            pp_curr = _clean_mpesa_setting(request.POST.get('paypal_currency', 'USD')).upper()
            if pp_curr in ('USD', 'EUR', 'GBP'):
                config.paypal_currency = pp_curr
            if _clean_mpesa_setting(request.POST.get('paypal_client_id', '')):
                config.paypal_client_id = _clean_mpesa_setting(request.POST['paypal_client_id'])
            if _clean_mpesa_setting(request.POST.get('paypal_webhook_id', '')):
                config.paypal_webhook_id = _clean_mpesa_setting(request.POST['paypal_webhook_id'])
            if _clean_mpesa_setting(request.POST.get('paypal_client_secret', '')):
                config.set_paypal_client_secret(_clean_mpesa_setting(request.POST['paypal_client_secret']))

        # Africa's Talking SMS
        config.at_sms_enabled = request.POST.get('at_sms_enabled') == 'on'
        at_env = request.POST.get('at_environment', config.ENV_SANDBOX)
        if at_env in dict(config.ENV_CHOICES):
            config.at_environment = at_env
        config.at_username = request.POST.get('at_username', '').strip()
        config.at_sender_id = request.POST.get('at_sender_id', '').strip()
        if request.POST.get('at_api_key', '').strip():
            config.set_at_api_key(request.POST['at_api_key'])

        # Legal Receipt Metadata
        config.organization_legal_name = request.POST.get('organization_legal_name', '').strip() or 'Beacons of Hope Network'
        config.organization_registration_number = request.POST.get('organization_registration_number', '').strip()
        config.organization_physical_address = request.POST.get('organization_physical_address', '').strip()
        config.receipt_contact_email = request.POST.get('receipt_contact_email', '').strip()
        config.receipt_signatory_name = request.POST.get('receipt_signatory_name', '').strip() or 'Finance Directorate'
        config.receipt_signatory_title = request.POST.get('receipt_signatory_title', '').strip() or 'Authorised Signatory'
        config.receipt_sequence_prefix = (request.POST.get('receipt_sequence_prefix', 'RCT').strip().upper() or 'RCT')[:10]

        config.save()
        AuditLog.log('PAYMENT_INTEGRATIONS_UPDATED', actor=request.user, details=f'Updated payment integrations ({config.mpesa_environment})', request=request)
        messages.success(request, 'Payment & Messaging Integration settings encrypted and saved.')
        return redirect('dashboard:integrations')

    recent_webhooks = PaymentWebhookLog.objects.order_by('-created_at')[:15]
    callback_path = reverse('donations:mpesa_callback', kwargs={'token': callback_token})
    return render(request, 'dashboard/integrations.html', {
        'page_title': 'Payment & SMS Integrations',
        'config': config,
        'masked': config.masked_secrets,
        'paypal_env': config.get_paypal_environment(),
        'paypal_base_url': config.get_paypal_base_url(),
        'paypal_currency': config.get_paypal_currency(),
        'paypal_active': config.is_paypal_active(),
        'mpesa_callback_preview': f'{base_url}{callback_path}' if base_url else callback_path,
        'paypal_webhook_preview': f'{base_url}/donations/webhooks/paypal/' if base_url else '/donations/webhooks/paypal/',
        'recent_webhooks': recent_webhooks,
    })


@admin_required
def paypal_integrations_view(request):
    """Superuser-only PayPal integration panel & configuration endpoint (HTTP 403 for non-superusers)."""
    if not request.user.is_superuser:
        return HttpResponseForbidden('Only Super Admins can view or manage PayPal integration settings.')

    from donations.models import PaymentIntegrationConfig, PaymentWebhookLog, _clean_mpesa_setting

    config = PaymentIntegrationConfig.get_solo()
    if request.method == 'POST':
        config.paypal_enabled = request.POST.get('paypal_enabled') == 'on'
        pp_env = _clean_mpesa_setting(request.POST.get('paypal_environment', config.PAYPAL_SANDBOX)).lower()
        if pp_env in dict(config.PAYPAL_ENV_CHOICES):
            config.paypal_environment = pp_env
        pp_curr = _clean_mpesa_setting(request.POST.get('paypal_currency', 'USD')).upper()
        if pp_curr in ('USD', 'EUR', 'GBP'):
            config.paypal_currency = pp_curr
        if _clean_mpesa_setting(request.POST.get('paypal_client_id', '')):
            config.paypal_client_id = _clean_mpesa_setting(request.POST['paypal_client_id'])
        if _clean_mpesa_setting(request.POST.get('paypal_webhook_id', '')):
            config.paypal_webhook_id = _clean_mpesa_setting(request.POST['paypal_webhook_id'])
        if _clean_mpesa_setting(request.POST.get('paypal_client_secret', '')):
            config.set_paypal_client_secret(_clean_mpesa_setting(request.POST['paypal_client_secret']))
        config.save()
        AuditLog.log(
            'PAYPAL_INTEGRATION_UPDATED',
            actor=request.user,
            details=f'Updated PayPal integration settings (env={config.get_paypal_environment()}, currency={config.get_paypal_currency()}, enabled={config.paypal_enabled})',
            request=request,
        )
        messages.success(request, 'PayPal integration settings encrypted and saved.')
        return redirect('dashboard:paypal_integrations')

    callback_token = config.get_or_create_callback_token()
    base_url = config.get_callback_base_url(request=request)
    callback_path = reverse('donations:mpesa_callback', kwargs={'token': callback_token})
    recent_webhooks = PaymentWebhookLog.objects.order_by('-created_at')[:15]
    return render(request, 'dashboard/integrations.html', {
        'page_title': 'PayPal Donations Integration',
        'config': config,
        'masked': config.masked_secrets,
        'focus_paypal': True,
        'paypal_env': config.get_paypal_environment(),
        'paypal_base_url': config.get_paypal_base_url(),
        'paypal_currency': config.get_paypal_currency(),
        'paypal_active': config.is_paypal_active(),
        'mpesa_callback_preview': f'{base_url}{callback_path}' if base_url else callback_path,
        'paypal_webhook_preview': f'{base_url}/donations/webhooks/paypal/' if base_url else '/donations/webhooks/paypal/',
        'recent_webhooks': recent_webhooks,
    })


@admin_required
def test_paypal_connection_view(request):
    """Superuser-only live PayPal OAuth + optional Webhook verification test (never logs or returns secrets)."""
    wants_json = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('Accept', '')
    )
    if not request.user.is_superuser:
        if wants_json:
            return JsonResponse({'ok': False, 'message': 'Only Super Admins can test PayPal gateway connections.'}, status=403)
        return HttpResponseForbidden('Only Super Admins can test PayPal gateway connections.')

    if request.method == 'POST':
        from donations.models import PaymentIntegrationConfig
        from donations.paypal import test_paypal_connection

        config = PaymentIntegrationConfig.get_solo()
        ok, msg, diag = test_paypal_connection(config)
        AuditLog.log('PAYPAL_CONNECTION_TESTED', actor=request.user, details=msg[:400], request=request)
        if wants_json:
            return JsonResponse({'ok': ok, 'message': msg, 'diagnostics': diag}, status=200 if ok else 400)
        if ok:
            messages.success(request, msg)
        else:
            messages.error(request, msg)
    return redirect('dashboard:paypal_integrations')


@admin_required
def test_mpesa_connection_view(request):
    """Test Daraja OAuth token retrieval with saved credentials and report clear diagnostics (Superuser only)."""
    if not request.user.is_superuser:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'ok': False, 'message': 'Only Super Admins can test M-Pesa Daraja gateway connections.'}, status=403)
        return HttpResponseForbidden('Only Super Admins can test M-Pesa Daraja gateway connections.')
    if request.method == 'POST':
        from donations.models import PaymentIntegrationConfig
        from donations.mpesa import test_daraja_connection

        config = PaymentIntegrationConfig.get_solo()
        ok, msg = test_daraja_connection(config, check_stk_product=True)
        AuditLog.log('MPESA_CONNECTION_TESTED', actor=request.user, details=msg, request=request)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'ok': ok, 'message': msg}, status=200 if ok else 400)
        if ok:
            messages.success(request, msg)
        else:
            messages.error(request, msg)
    return redirect('dashboard:integrations')


@admin_required
def test_sms_connection_view(request):
    """Send a test SMS via configured Africa's Talking credentials."""
    if request.method == 'POST':
        from donations.sms import send_africastalking_sms

        phone = request.POST.get('test_phone', '').strip()
        ok, msg = send_africastalking_sms(phone, 'Beacons of Hope SMS gateway verification test message.')
        if ok:
            messages.success(request, msg)
        else:
            messages.error(request, msg)
    return redirect('dashboard:integrations')


# ==========================================
# MEMBER COMMUNICATIONS COMMAND CENTER (PART 4)
# ==========================================

@admin_required
def member_communications_view(request):
    """
    Admin Command Center for Member Portal Communications:
    Create, schedule, edit, delete, and preview Member Announcements, Member Events,
    and Members-Only Resources, and inspect who has read each announcement or RSVP'd to events.
    """
    from django.utils.dateparse import parse_date, parse_datetime
    from accounts.models import (
        MemberAnnouncement,
        MemberEvent,
        MemberEventRegistration,
        MemberResource,
        Profile,
        user_matches_audience,
    )
    from core.sanitizer import sanitize_rich_text
    from programs.models import Program

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()

        # --- 1. Announcements CRUD ---
        if action in ('create_announcement', 'edit_announcement'):
            ann_id = request.POST.get('announcement_id', '').strip()
            if action == 'edit_announcement' and ann_id.isdigit():
                ann = get_object_or_404(MemberAnnouncement, pk=int(ann_id))
            else:
                ann = MemberAnnouncement(created_by=request.user)

            title = request.POST.get('title', '').strip()
            content = sanitize_rich_text(request.POST.get('content', '').strip())
            if not title or not content:
                messages.error(request, 'Announcement title and message content are required.')
                return redirect('dashboard:member_communications')

            ann.title = title[:220]
            ann.summary = request.POST.get('summary', '').strip()[:350]
            ann.content = content
            cat = request.POST.get('category', 'general').strip()
            if cat in dict(MemberAnnouncement.CATEGORY_CHOICES):
                ann.category = cat
            imp = request.POST.get('importance', MemberAnnouncement.IMPORTANCE_NORMAL).strip()
            if imp in dict(MemberAnnouncement.IMPORTANCE_CHOICES):
                ann.importance = imp
            aud = request.POST.get('audience', MemberAnnouncement.AUDIENCE_ALL).strip()
            if aud in dict(MemberAnnouncement.AUDIENCE_CHOICES):
                ann.audience = aud

            pub_raw = request.POST.get('publish_at', '').strip()
            if pub_raw:
                parsed_pub = parse_datetime(pub_raw)
                if parsed_pub:
                    ann.publish_at = timezone.make_aware(parsed_pub) if timezone.is_naive(parsed_pub) else parsed_pub
            elif not ann.pk:
                ann.publish_at = timezone.now()

            exp_raw = request.POST.get('expires_at', '').strip()
            if exp_raw:
                parsed_exp = parse_datetime(exp_raw)
                ann.expires_at = (
                    (timezone.make_aware(parsed_exp) if timezone.is_naive(parsed_exp) else parsed_exp)
                    if parsed_exp
                    else None
                )
            else:
                ann.expires_at = None

            ann.is_pinned = request.POST.get('is_pinned') == 'on'
            ann.is_published = request.POST.get('is_published', 'on') == 'on'
            ann.send_email_copy = request.POST.get('send_email_copy') == 'on'
            if request.FILES.get('attachment'):
                ann.attachment = request.FILES['attachment']
            ann.save()

            AuditLog.log(
                'MEMBER_ANNOUNCEMENT_SAVED',
                actor=request.user,
                target_model='MemberAnnouncement',
                target_id=ann.id,
                details=f'{ann.title} (audience={ann.audience}, importance={ann.importance})',
                request=request,
            )

            # Create in-app notification & optional email copy when newly published
            if action == 'create_announcement' and ann.is_published:
                notif_type = (
                    Notification.TYPE_URGENT
                    if ann.importance == MemberAnnouncement.IMPORTANCE_URGENT
                    else (
                        Notification.TYPE_WARNING
                        if ann.importance == MemberAnnouncement.IMPORTANCE_IMPORTANT
                        else Notification.TYPE_INFO
                    )
                )
                approved_users = User.objects.filter(
                    is_active=True,
                    profile__status=Profile.STATUS_APPROVED,
                ).select_related('profile')
                for target_u in approved_users:
                    if user_matches_audience(target_u, ann.audience):
                        Notification.create_for_user(
                            user=target_u,
                            title=f'New Announcement: {ann.title[:120]}',
                            message=ann.summary or ann.title,
                            link_url='/accounts/portal/?tab=announcements',
                            notification_type=notif_type,
                        )
                        if ann.send_email_copy and target_u.email:
                            pref = getattr(target_u, 'notification_preferences', None)
                            if pref is None or pref.email_on_announcements:
                                try:
                                    from mailer.services import send_custom_email
                                    send_custom_email(
                                        subject=f'[{ann.get_importance_display()}] {ann.title}',
                                        recipient_list=[target_u.email],
                                        html_Message=ann.content,
                                    )
                                except Exception:
                                    pass

            messages.success(request, f'Announcement "{ann.title}" saved.')
            return redirect('dashboard:member_communications')

        elif action == 'delete_announcement':
            ann_id = request.POST.get('announcement_id', '').strip()
            if ann_id.isdigit():
                ann = get_object_or_404(MemberAnnouncement, pk=int(ann_id))
                title = ann.title
                ann.delete()
                AuditLog.log('MEMBER_ANNOUNCEMENT_DELETED', actor=request.user, target_model='MemberAnnouncement', target_id=ann_id, details=title, request=request)
                messages.success(request, f'Announcement "{title}" deleted.')
            return redirect('dashboard:member_communications')

        # --- 2. Member Events CRUD ---
        elif action in ('create_event', 'edit_event'):
            ev_id = request.POST.get('event_id', '').strip()
            if action == 'edit_event' and ev_id.isdigit():
                ev = get_object_or_404(MemberEvent, pk=int(ev_id))
            else:
                ev = MemberEvent(created_by=request.user)

            title = request.POST.get('title', '').strip()
            desc = request.POST.get('description', '').strip()
            ev_date_raw = request.POST.get('event_date', '').strip()
            if not title or not ev_date_raw:
                messages.error(request, 'Event title and date/time are required.')
                return redirect('dashboard:member_communications')

            parsed_dt = parse_datetime(ev_date_raw)
            if not parsed_dt:
                parsed_d = parse_date(ev_date_raw)
                if parsed_d:
                    from datetime import datetime as dt_cls, time as time_cls
                    parsed_dt = dt_cls.combine(parsed_d, time_cls(9, 0))
            if not parsed_dt:
                messages.error(request, 'Invalid event date format.')
                return redirect('dashboard:member_communications')

            ev.title = title[:220]
            ev.description = desc
            ev.event_date = timezone.make_aware(parsed_dt) if timezone.is_naive(parsed_dt) else parsed_dt
            ev.location = request.POST.get('location', 'Kisii Training Center / Online').strip()[:200]
            cat = request.POST.get('category', 'session').strip()
            if cat in dict(MemberEvent.CATEGORY_CHOICES):
                ev.category = cat
            aud = request.POST.get('audience', MemberAnnouncement.AUDIENCE_ALL).strip()
            if aud in dict(MemberAnnouncement.AUDIENCE_CHOICES):
                ev.audience = aud

            prog_id = request.POST.get('program', '').strip()
            ev.program_id = int(prog_id) if prog_id.isdigit() else None

            deadline_raw = request.POST.get('registration_deadline', '').strip()
            ev.registration_deadline = parse_date(deadline_raw) if deadline_raw else None

            try:
                ev.max_attendees = max(0, int(request.POST.get('max_attendees', '0') or 0))
            except ValueError:
                ev.max_attendees = 0
            ev.allow_rsvp = request.POST.get('allow_rsvp', 'on') == 'on'
            ev.is_published = request.POST.get('is_published', 'on') == 'on'
            ev.save()

            AuditLog.log('MEMBER_EVENT_SAVED', actor=request.user, target_model='MemberEvent', target_id=ev.id, details=ev.title, request=request)
            messages.success(request, f'Event "{ev.title}" saved.')
            return redirect('dashboard:member_communications')

        elif action == 'delete_event':
            ev_id = request.POST.get('event_id', '').strip()
            if ev_id.isdigit():
                ev = get_object_or_404(MemberEvent, pk=int(ev_id))
                title = ev.title
                ev.delete()
                AuditLog.log('MEMBER_EVENT_DELETED', actor=request.user, target_model='MemberEvent', target_id=ev_id, details=title, request=request)
                messages.success(request, f'Event "{title}" deleted.')
            return redirect('dashboard:member_communications')

        elif action == 'toggle_attendance':
            reg_id = request.POST.get('registration_id', '').strip()
            if reg_id.isdigit():
                reg = get_object_or_404(MemberEventRegistration, pk=int(reg_id))
                reg.attended = not reg.attended
                reg.certificate_issued = reg.attended
                reg.save(update_fields=['attended', 'certificate_issued'])
                messages.success(request, f'Updated attendance & certificate status for {reg.user.username}.')
            return redirect('dashboard:member_communications')

        # --- 3. Member Resources CRUD ---
        elif action in ('create_resource', 'edit_resource'):
            res_id = request.POST.get('resource_id', '').strip()
            if action == 'edit_resource' and res_id.isdigit():
                res_obj = get_object_or_404(MemberResource, pk=int(res_id))
            else:
                res_obj = MemberResource(created_by=request.user)

            title = request.POST.get('title', '').strip()
            if not title:
                messages.error(request, 'Resource title is required.')
                return redirect('dashboard:member_communications')
            if not res_obj.pk and not request.FILES.get('file'):
                messages.error(request, 'Please select a document file to upload.')
                return redirect('dashboard:member_communications')

            res_obj.title = title[:220]
            res_obj.description = request.POST.get('description', '').strip()
            cat = request.POST.get('category', 'guide').strip()
            if cat in dict(MemberResource.CATEGORY_CHOICES):
                res_obj.category = cat
            aud = request.POST.get('audience', MemberAnnouncement.AUDIENCE_ALL).strip()
            if aud in dict(MemberAnnouncement.AUDIENCE_CHOICES):
                res_obj.audience = aud
            res_obj.is_published = request.POST.get('is_published', 'on') == 'on'
            if request.FILES.get('file'):
                res_obj.file = request.FILES['file']
            res_obj.save()

            AuditLog.log('MEMBER_RESOURCE_SAVED', actor=request.user, target_model='MemberResource', target_id=res_obj.id, details=res_obj.title, request=request)
            messages.success(request, f'Resource "{res_obj.title}" saved.')
            return redirect('dashboard:member_communications')

        elif action == 'delete_resource':
            res_id = request.POST.get('resource_id', '').strip()
            if res_id.isdigit():
                res_obj = get_object_or_404(MemberResource, pk=int(res_id))
                title = res_obj.title
                res_obj.delete()
                AuditLog.log('MEMBER_RESOURCE_DELETED', actor=request.user, target_model='MemberResource', target_id=res_id, details=title, request=request)
                messages.success(request, f'Resource "{title}" deleted.')
            return redirect('dashboard:member_communications')

    announcements = list(
        MemberAnnouncement.objects.select_related('created_by')
        .prefetch_related('reads__user')
        .order_by('-is_pinned', '-publish_at', '-created_at')
    )
    events = list(
        MemberEvent.objects.select_related('program', 'created_by')
        .prefetch_related('registrations__user')
        .order_by('-event_date')
    )
    resources = list(
        MemberResource.objects.select_related('created_by')
        .order_by('-created_at')
    )

    return render(request, 'dashboard/member_communications.html', {
        'page_title': 'Member Portal & Communications',
        'announcements': announcements,
        'events': events,
        'resources': resources,
        'programs': Program.objects.filter(is_active=True).order_by('title'),
        'audience_choices': MemberAnnouncement.AUDIENCE_CHOICES,
        'importance_choices': MemberAnnouncement.IMPORTANCE_CHOICES,
        'ann_category_choices': MemberAnnouncement.CATEGORY_CHOICES,
        'event_category_choices': MemberEvent.CATEGORY_CHOICES,
        'resource_category_choices': MemberResource.CATEGORY_CHOICES,
    })


# ==========================================
# CATEGORIES & TYPED OPTIONS MANAGEMENT (PART 1)
# ==========================================

@admin_required
def categories_manage_view(request):
    """
    Admin Command Center for viewing, creating, renaming, merging, toggling,
    reordering, reassigning, and soft-deleting categories & types across all 9 modules:
    - Program Tracks, Opportunity Categories, Partnership Support Types,
      Story Categories, News & Event Categories, FAQ Categories,
      Transparency Document Types, Partner Tiers, and Gallery Album Categories.
    - Super Admin & permitted Admin: full CRUD + Delete / Reassign & Delete.
    - Non-admin / unauthorized Admin: HTTP 403 PermissionDenied.
    """
    from django.core.exceptions import PermissionDenied, ValidationError
    from accounts.models import is_superuser_or_superadmin, user_can_manage_categories
    from core.models import TypedOption
    from core.taxonomy import (
        create_typed_option,
        delete_typed_option,
        get_bulk_usage_breakdowns,
        merge_typed_options,
        reassign_and_delete_typed_option,
        rename_typed_option,
        reorder_typed_option,
        sync_all_scopes_to_typed_options,
        toggle_typed_option_active,
    )

    if not user_can_manage_categories(request.user):
        raise PermissionDenied('You do not have permission to manage Categories & Types.')

    in_use_option_id = request.GET.get('in_use', '').strip()

    def _parse_opt_id(raw_val: str):
        val = (raw_val or '').strip()
        if not val.isdigit():
            return None
        return int(val)

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()

        if action == 'create':
            scope = (request.POST.get('scope') or '').strip()
            raw_name = request.POST.get('name', '')
            try:
                _, msg = create_typed_option(scope, raw_name, actor=request.user, request=request)
                messages.success(request, msg)
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
            return redirect('dashboard:categories_manage')

        elif action == 'rename':
            opt_id = _parse_opt_id(request.POST.get('option_id', ''))
            if opt_id is None:
                messages.error(request, 'Invalid category specified for rename.')
                return redirect('dashboard:categories_manage')
            opt = TypedOption.objects.filter(pk=opt_id, is_deleted=False).first()
            if not opt:
                messages.warning(request, 'That category was already deleted or merged by another administrator.')
                return redirect('dashboard:categories_manage')
            new_name = request.POST.get('new_name', '')
            try:
                _, msg = rename_typed_option(opt, new_name, actor=request.user, request=request)
                messages.success(request, msg)
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
            return redirect('dashboard:categories_manage')

        elif action == 'merge':
            src_id = _parse_opt_id(request.POST.get('source_id', ''))
            tgt_id = _parse_opt_id(request.POST.get('target_id', ''))
            if src_id is None or tgt_id is None:
                messages.error(request, 'Please choose valid source and target categories to merge.')
                return redirect('dashboard:categories_manage')
            src = TypedOption.objects.filter(pk=src_id, is_deleted=False).first()
            tgt = TypedOption.objects.filter(pk=tgt_id, is_deleted=False).first()
            if not src or not tgt:
                messages.warning(request, 'One of the selected categories was already merged or deleted.')
                return redirect('dashboard:categories_manage')
            try:
                src_name = src.name
                tgt_name = tgt.name
                updated_count = merge_typed_options(src, tgt, actor=request.user, request=request)
                messages.success(
                    request,
                    f'Merged "{src_name}" into "{tgt_name}". {updated_count} linked record(s) moved and "{src_name}" retired to Trash.',
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect('dashboard:categories_manage')

        elif action == 'toggle':
            opt_id = _parse_opt_id(request.POST.get('option_id', ''))
            if opt_id is None:
                messages.error(request, 'Invalid category specified.')
                return redirect('dashboard:categories_manage')
            opt = TypedOption.objects.filter(pk=opt_id, is_deleted=False).first()
            if not opt:
                messages.warning(request, 'That category was already removed or modified.')
                return redirect('dashboard:categories_manage')
            try:
                is_now_active = toggle_typed_option_active(opt, actor=request.user, request=request)
                state_label = 'enabled' if is_now_active else 'disabled'
                messages.success(request, f'Category "{opt.name}" {state_label}.')
            except TypedOption.DoesNotExist:
                messages.warning(request, 'That category was already removed or modified.')
            return redirect('dashboard:categories_manage')

        elif action == 'reorder':
            opt_id = _parse_opt_id(request.POST.get('option_id', ''))
            raw_order = request.POST.get('display_order', '0').strip()
            if opt_id is None:
                messages.error(request, 'Invalid category specified.')
                return redirect('dashboard:categories_manage')
            opt = TypedOption.objects.filter(pk=opt_id, is_deleted=False).first()
            if not opt:
                messages.warning(request, 'That category was already removed or modified.')
                return redirect('dashboard:categories_manage')
            try:
                new_order = int(raw_order)
            except ValueError:
                messages.error(request, 'Display order must be a whole number.')
                return redirect('dashboard:categories_manage')
            try:
                reorder_typed_option(opt, new_order, actor=request.user, request=request)
                messages.success(request, f'Updated display order for "{opt.name}" to {max(0, new_order)}.')
            except TypedOption.DoesNotExist:
                messages.warning(request, 'That category was already removed or modified.')
            return redirect('dashboard:categories_manage')

        elif action == 'reassign_delete':
            src_id = _parse_opt_id(request.POST.get('option_id', ''))
            tgt_id = _parse_opt_id(request.POST.get('target_id', ''))
            if src_id is None or tgt_id is None:
                messages.error(request, 'Please select a valid replacement category.')
                return redirect('dashboard:categories_manage')
            src = TypedOption.objects.filter(pk=src_id, is_deleted=False).first()
            tgt = TypedOption.objects.filter(pk=tgt_id, is_deleted=False).first()
            if not src or not tgt:
                messages.warning(request, 'One of the selected categories was already deleted or merged.')
                return redirect('dashboard:categories_manage')
            try:
                src_name = src.name
                tgt_name = tgt.name
                updated_count = reassign_and_delete_typed_option(src, tgt, actor=request.user, request=request)
                messages.success(
                    request,
                    f'Reassigned {updated_count} record(s) from "{src_name}" to "{tgt_name}" and moved "{src_name}" to Trash.',
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect('dashboard:categories_manage')

        elif action == 'delete':
            opt_id = _parse_opt_id(request.POST.get('option_id', ''))
            if opt_id is None:
                messages.error(request, 'Invalid category specified for deletion.')
                return redirect('dashboard:categories_manage')
            opt = TypedOption.objects.filter(pk=opt_id, is_deleted=False).first()
            if not opt:
                messages.warning(request, 'That category has already been moved to Trash.')
                return redirect('dashboard:categories_manage')
            try:
                opt_name = opt.name
                delete_typed_option(opt, actor=request.user, request=request)
                messages.success(request, f'Moved unused category "{opt_name}" to Trash (Super Admin can restore or purge).')
            except ValueError as exc:
                messages.error(request, f'{exc} Use "Reassign & Delete" on that row to move linked items first.')
                return redirect(f"{reverse('dashboard:categories_manage')}?in_use={opt.pk}")
            return redirect('dashboard:categories_manage')

        else:
            messages.error(request, 'Unknown category action requested.')
            return redirect('dashboard:categories_manage')

    # Single query to load all active/disabled TypedOptions across all 9 scopes
    all_visible_options = list(
        TypedOption.objects.filter(is_deleted=False).order_by('scope', 'display_order', 'name')
    )
    if not all_visible_options and not TypedOption.objects.exists():
        # Fresh empty database only: seed initial defaults once
        sync_all_scopes_to_typed_options(seed_legacy_if_empty=True)
        all_visible_options = list(
            TypedOption.objects.filter(is_deleted=False).order_by('scope', 'display_order', 'name')
        )

    # Fixed O(1) bulk usage count aggregation (11 GROUP BY queries total regardless of option/record volume)
    usage_map = get_bulk_usage_breakdowns(all_visible_options)

    options_by_scope = {sc: [] for sc, _ in TypedOption.SCOPE_CHOICES}
    for opt in all_visible_options:
        if opt.scope in options_by_scope:
            options_by_scope[opt.scope].append(opt)

    grouped_sections = []
    for scope_code, scope_label in TypedOption.SCOPE_CHOICES:
        options_qs = options_by_scope.get(scope_code, [])
        active_targets = [o for o in options_qs if o.is_active]
        active_target_count = len(active_targets)
        rows = []
        for opt in options_qs:
            usage = usage_map.get(opt.pk, {'total': 0, 'breakdown': []})
            has_other_targets = active_target_count > (1 if opt.is_active else 0)
            rows.append({
                'option': opt,
                'usage_total': usage['total'],
                'usage_breakdown': usage['breakdown'],
                'has_other_targets': has_other_targets,
                'is_in_use_blocked': (in_use_option_id == str(opt.pk)),
            })
        grouped_sections.append({
            'scope': scope_code,
            'label': scope_label,
            'rows': rows,
            'active_targets': [{'id': o.pk, 'name': o.name} for o in active_targets],
        })

    return render(request, 'dashboard/categories.html', {
        'page_title': 'Categories & Types Manager',
        'grouped_sections': grouped_sections,
        'scope_choices': TypedOption.SCOPE_CHOICES,
        'can_delete_categories': user_can_manage_categories(request.user),
        'is_super_admin': is_superuser_or_superadmin(request.user),
    })




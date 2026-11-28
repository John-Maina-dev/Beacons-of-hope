import csv
import os
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.storage import default_storage
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.text import slugify

from accounts.mixins import admin_required
from accounts.models import (
    Profile,
    RolePermission,
    is_last_superuser,
    is_superuser_or_superadmin,
    user_can_delete,
    user_can_edit,
    user_can_manage_categories,
    user_can_manage_roles,
)
from admissions.models import Cohort, TraineeApplication
from core.branding import process_inline_editor_image
from core.models import (
    AuditLog,
    Category,
    ContentPage,
    FAQ,
    HeroSlide,
    ImpactStat,
    NewsEvent,
    PartnerLogo,
    Story,
    StorySubmission,
    TeamMember,
    Testimonial,
    TypedOption,
)
from core.sanitizer import sanitize_rich_text
from core.taxonomy import normalize_typed_value
from django.core.cache import cache
from donations.models import Donation, TransparencyDocument
from gallery.models import Album, MediaItem
from mailer.models import EmailLog, EmailTemplate, NewsletterSubscriber
from notifications.models import ContactMessage, Notification
from partnerships.models import PartnerOrganization, PartnershipProposal
from programs.models import Program
from volunteers.models import VolunteerApplication, VolunteerOpportunity


def _require_edit(user, scope='general'):
    if not user_can_edit(user, scope):
        raise PermissionDenied(f'Your role does not have permission to edit {scope} records.')


def _require_delete(user, scope='general'):
    if not user_can_delete(user, scope):
        raise PermissionDenied(f'Your role does not have permission to delete {scope} records.')


def _require_superadmin(user):
    if not is_superuser_or_superadmin(user):
        raise PermissionDenied('This action is restricted to Super Admins.')


# ==========================================
# 1. INLINE EDITOR PHOTO UPLOAD
# ==========================================
@admin_required
def editor_upload_image_view(request):
    """Upload & resize an image dragged or selected inside the plain-English rich-text editor."""
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'POST required'}, status=405)

    uploaded = request.FILES.get('image')
    alt_text = request.POST.get('alt_text', '').strip() or 'Community impact photo'
    try:
        clean_file, width, height = process_inline_editor_image(uploaded)
        saved_path = default_storage.save(f'editor/{clean_file.name}', clean_file)
        file_url = default_storage.url(saved_path)
        AuditLog.log(
            'EDITOR_PHOTO_UPLOADED',
            actor=request.user,
            target_model='EditorImage',
            target_id=saved_path,
            details=f'Uploaded inline photo ({width}x{height}): {alt_text}',
            request=request,
        )
        return JsonResponse({'ok': True, 'url': file_url, 'alt': alt_text, 'width': width, 'height': height})
    except ValidationError as exc:
        return JsonResponse({'ok': False, 'error': ' '.join(exc.messages)}, status=400)
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=500)


# ==========================================
# 2. USERS & ROLE PERMISSIONS MATRIX
# ==========================================
@admin_required
def user_edit_view(request, user_id):
    """View & edit full profile, placement, and multi-role assignments for a user."""
    _require_edit(request.user, 'people')
    target_user = get_object_or_404(User, pk=user_id)
    prof, _ = Profile.objects.get_or_create(user=target_user)

    actor_is_super = is_superuser_or_superadmin(request.user)
    target_is_super = is_superuser_or_superadmin(target_user)
    url_name = getattr(getattr(request, 'resolver_match', None), 'url_name', '')

    if target_is_super and not actor_is_super:
        if request.method == 'POST' or url_name == 'user_edit':
            raise PermissionDenied('Only a Super Admin can edit a Super Admin account.')

    can_edit_target = actor_is_super or not target_is_super
    can_manage_target_roles = user_can_manage_roles(request.user) and can_edit_target

    if request.method == 'POST':
        old_vals = {
            'username': target_user.username,
            'email': target_user.email,
            'first_name': target_user.first_name,
            'last_name': target_user.last_name,
            'role': prof.role,
            'status': prof.status,
            'phone': prof.phone,
            'is_active': target_user.is_active,
            'email_verified': prof.email_verified,
        }

        new_username = request.POST.get('username', target_user.username).strip()
        if new_username and new_username != target_user.username:
            if User.objects.filter(username=new_username).exclude(pk=target_user.pk).exists():
                messages.error(request, f'Username "{new_username}" is already taken.')
                return redirect('dashboard:user_detail', user_id=target_user.pk)
            target_user.username = new_username

        target_user.first_name = request.POST.get('first_name', target_user.first_name).strip()
        target_user.last_name = request.POST.get('last_name', target_user.last_name).strip()
        target_user.email = request.POST.get('email', target_user.email).strip()

        if 'is_active_present' in request.POST or 'is_active' in request.POST:
            desired_active = request.POST.get('is_active') in ('on', 'true', '1', 'True')
            if not desired_active:
                if target_user.pk == request.user.pk:
                    messages.error(request, 'You cannot deactivate your own active account.')
                    return redirect('dashboard:user_detail', user_id=target_user.pk)
                if is_last_superuser(target_user):
                    messages.error(request, 'Cannot deactivate the last Super Admin account in the system.')
                    return redirect('dashboard:user_detail', user_id=target_user.pk)
            target_user.is_active = desired_active

        target_user.save()

        prof.phone = request.POST.get('phone', prof.phone).strip()
        prof.interest = request.POST.get('interest', prof.interest).strip()

        if 'email_verified_present' in request.POST or 'email_verified' in request.POST:
            desired_verified = request.POST.get('email_verified') in ('on', 'true', '1', 'True')
            if desired_verified and not prof.email_verified:
                prof.email_verified = True
                prof.email_verified_at = timezone.now()
            elif not desired_verified and prof.email_verified:
                prof.email_verified = False
                prof.email_verified_at = None

        new_status = request.POST.get('status', prof.status).strip()
        if new_status in dict(Profile.STATUS_CHOICES):
            if new_status in (Profile.STATUS_SUSPENDED, Profile.STATUS_REJECTED):
                if target_user.pk == request.user.pk:
                    messages.error(request, 'You cannot suspend or reject your own active account.')
                    return redirect('dashboard:user_detail', user_id=target_user.pk)
                if is_last_superuser(target_user):
                    messages.error(request, 'Cannot suspend or reject the last Super Admin account.')
                    return redirect('dashboard:user_detail', user_id=target_user.pk)
            prof.status = new_status
            if new_status == Profile.STATUS_APPROVED:
                prof.email_verified = True
                if not prof.email_verified_at:
                    prof.email_verified_at = timezone.now()
                if not prof.approved_at:
                    prof.approved_at = timezone.now()
                    prof.approved_by = request.user

        prof.save()

        # Role / Multi-role assignment (strict server-side enforcement)
        submitted_role = request.POST.get('role')
        submitted_comm_roles = request.POST.getlist('community_roles')
        role_controls_present = '_role_controls_present' in request.POST
        role_actually_changed = (
            submitted_role is not None and submitted_role.strip() != old_vals['role']
        ) or (role_controls_present)

        from accounts.services import change_user_roles, handle_user_deactivation, place_user

        if role_actually_changed and (
            (submitted_role and submitted_role.strip() != old_vals['role']) or submitted_comm_roles
        ):
            if not user_can_manage_roles(request.user):
                raise PermissionDenied('You do not have permission to change user roles.')
            confirm_word = request.POST.get('confirm_superadmin', '').strip()
            try:
                res = change_user_roles(
                    target_user,
                    actor=request.user,
                    new_role=(submitted_role.strip() if submitted_role else prof.role),
                    community_roles=submitted_comm_roles if role_controls_present else None,
                    confirm_superadmin=confirm_word,
                    request=request,
                    send_notifications=True,
                )
                if res.get('email_warning'):
                    messages.warning(request, res['email_warning'])
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
                return redirect('dashboard:user_detail', user_id=target_user.pk)
        else:
            prof.sync_role_and_groups(save_user=True)
            new_user_type = request.POST.get('user_type')
            also_vol = ('also_volunteer' in request.POST) if '_user_placement_controls' in request.POST else None
            also_mnt = ('also_mentor' in request.POST) if '_user_placement_controls' in request.POST else None
            if prof.status in (Profile.STATUS_REJECTED, Profile.STATUS_SUSPENDED):
                handle_user_deactivation(target_user, new_status=prof.status, actor=request.user, request=request)
            elif new_user_type is not None or prof.status == Profile.STATUS_APPROVED:
                place_user(
                    target_user,
                    actor=request.user,
                    new_user_type=(new_user_type if new_user_type is not None else None),
                    also_volunteer=also_vol,
                    also_mentor=also_mnt,
                    send_notifications=False,
                    request=request,
                )

        prof.refresh_from_db()
        target_user.refresh_from_db()
        new_vals = {
            'username': target_user.username,
            'email': target_user.email,
            'first_name': target_user.first_name,
            'last_name': target_user.last_name,
            'role': prof.role,
            'status': prof.status,
            'phone': prof.phone,
            'is_active': target_user.is_active,
            'email_verified': prof.email_verified,
        }
        AuditLog.log(
            'USER_UPDATED',
            actor=request.user,
            target_model='User',
            target_id=target_user.pk,
            details=f'Updated user account {target_user.username}',
            request=request,
            old_values=old_vals,
            new_values=new_vals,
        )
        messages.success(request, f'User "{target_user.username}" updated successfully.')
        return redirect('dashboard:user_detail', user_id=target_user.pk)

    from django.contrib.auth.models import Group
    custom_groups = list(Group.objects.exclude(name__in=('SuperAdmin', 'Admin', 'User')).order_by('name'))
    target_custom_group_names = set(target_user.groups.values_list('name', flat=True))
    recent_audit_logs = list(
        AuditLog.objects.filter(target_model='User', target_id=str(target_user.pk)).select_related('actor').order_by('-timestamp')[:15]
    )
    trainee_apps_count = TraineeApplication.objects.filter(Q(user=target_user) | Q(email__iexact=target_user.email)).count() if target_user.email else TraineeApplication.objects.filter(user=target_user).count()
    volunteer_apps_count = VolunteerApplication.objects.filter(Q(user=target_user) | Q(email__iexact=target_user.email)).count() if target_user.email else VolunteerApplication.objects.filter(user=target_user).count()
    donations_count = Donation.objects.filter(Q(user=target_user) | Q(email__iexact=target_user.email)).count() if target_user.email else Donation.objects.filter(user=target_user).count()

    active_community_roles = set()
    if prof.user_type:
        active_community_roles.add(prof.user_type)
    if prof.is_student:
        active_community_roles.add(Profile.TYPE_STUDENT)
    if prof.is_volunteer:
        active_community_roles.add(Profile.TYPE_VOLUNTEER)
    if prof.is_mentor:
        active_community_roles.add(Profile.TYPE_MENTOR)
    if prof.is_intern:
        active_community_roles.add(Profile.TYPE_INTERN)
    if prof.is_donor:
        active_community_roles.add(Profile.TYPE_DONOR)
    if prof.is_partner:
        active_community_roles.add(Profile.TYPE_PARTNER)
    if not active_community_roles:
        active_community_roles.add(Profile.TYPE_SUPPORTER)

    return render(
        request,
        'dashboard/user_detail.html',
        {
            'page_title': f'User Account: {target_user.get_full_name() or target_user.username}',
            'target_user': target_user,
            'target_profile': prof,
            'can_edit_target': can_edit_target,
            'can_manage_target_roles': can_manage_target_roles,
            'actor_is_super': actor_is_super,
            'target_is_super': target_is_super,
            'is_last_super_target': is_last_superuser(target_user),
            'status_choices': Profile.STATUS_CHOICES,
            'role_choices': Profile.ROLE_CHOICES,
            'user_type_choices': [(c, l) for c, l in Profile.USER_TYPE_CHOICES if c],
            'active_community_roles': active_community_roles,
            'custom_groups': custom_groups,
            'target_custom_group_names': target_custom_group_names,
            'recent_audit_logs': recent_audit_logs,
            'trainee_apps_count': trainee_apps_count,
            'volunteer_apps_count': volunteer_apps_count,
            'donations_count': donations_count,
        },
    )


@admin_required
def role_permissions_update_view(request):
    """Super Admin updates the Role Permissions Matrix for non-superuser roles."""
    _require_superadmin(request.user)
    if request.method == 'POST':
        for role_code in (Profile.ROLE_ADMIN, Profile.ROLE_USER):
            perm_obj = RolePermission.get_for_role(role_code)
            old_vals = {
                'can_create': perm_obj.can_create,
                'can_edit': perm_obj.can_edit,
                'can_delete': perm_obj.can_delete,
                'can_manage_content': perm_obj.can_manage_content,
                'can_manage_people': perm_obj.can_manage_people,
                'can_manage_donations': perm_obj.can_manage_donations,
                'can_manage_partnerships': perm_obj.can_manage_partnerships,
                'can_manage_categories': perm_obj.can_manage_categories,
                'can_manage_roles': perm_obj.can_manage_roles,
            }
            prefix = f'{role_code}_'
            perm_obj.can_create = request.POST.get(prefix + 'can_create') == 'on'
            perm_obj.can_edit = request.POST.get(prefix + 'can_edit') == 'on'
            perm_obj.can_delete = request.POST.get(prefix + 'can_delete') == 'on'
            perm_obj.can_manage_content = request.POST.get(prefix + 'can_manage_content') == 'on'
            perm_obj.can_manage_people = request.POST.get(prefix + 'can_manage_people') == 'on'
            perm_obj.can_manage_donations = request.POST.get(prefix + 'can_manage_donations') == 'on'
            if (prefix + 'can_manage_partnerships') in request.POST or 'partnerships_matrix_present' in request.POST:
                perm_obj.can_manage_partnerships = request.POST.get(prefix + 'can_manage_partnerships') == 'on'
            if (prefix + 'can_manage_categories') in request.POST or 'extended_role_matrix_present' in request.POST:
                perm_obj.can_manage_categories = request.POST.get(prefix + 'can_manage_categories') == 'on'
            if (prefix + 'can_manage_roles') in request.POST or 'extended_role_matrix_present' in request.POST:
                perm_obj.can_manage_roles = request.POST.get(prefix + 'can_manage_roles') == 'on'
            new_vals = {
                'can_create': perm_obj.can_create,
                'can_edit': perm_obj.can_edit,
                'can_delete': perm_obj.can_delete,
                'can_manage_content': perm_obj.can_manage_content,
                'can_manage_people': perm_obj.can_manage_people,
                'can_manage_donations': perm_obj.can_manage_donations,
                'can_manage_partnerships': perm_obj.can_manage_partnerships,
                'can_manage_categories': perm_obj.can_manage_categories,
                'can_manage_roles': perm_obj.can_manage_roles,
            }
            changed_perm_fields = [k for k, v in new_vals.items() if old_vals.get(k) != v]
            if not changed_perm_fields:
                continue
            perm_obj.save(update_fields=changed_perm_fields + ['updated_at'])
            AuditLog.log(
                'ROLE_PERMISSIONS_UPDATED',
                actor=request.user,
                target_model='RolePermission',
                target_id=role_code,
                details=f'Updated permissions matrix for role: {role_code}',
                request=request,
                old_values=old_vals,
                new_values=new_vals,
            )
        messages.success(request, 'Role permissions matrix updated. Server-side permissions are now active.')
    return redirect('dashboard:users')


# ==========================================
# 3. VOLUNTEERS CRUD & SOFT DELETE
# ==========================================
@admin_required
def volunteer_application_edit_view(request, application_id):
    """Edit all fields of a VolunteerApplication."""
    _require_edit(request.user, 'people')
    app = get_object_or_404(VolunteerApplication, pk=application_id)
    if request.method == 'POST':
        old_vals = {
            'full_name': app.full_name,
            'email': app.email,
            'phone': app.phone,
            'status': app.status,
            'applicant_type': app.applicant_type,
        }
        app.full_name = request.POST.get('full_name', app.full_name).strip()
        app.email = request.POST.get('email', app.email).strip()
        app.phone = request.POST.get('phone', app.phone).strip()
        app.country_of_origin = request.POST.get('country_of_origin', app.country_of_origin).strip()
        if request.POST.get('applicant_type') in dict(VolunteerApplication.APPLICANT_TYPE_CHOICES):
            app.applicant_type = request.POST.get('applicant_type')
        raw_interest = request.POST.get('area_of_interest')
        if raw_interest and raw_interest.strip():
            try:
                app.area_of_interest = normalize_typed_value(
                    TypedOption.SCOPE_OPPORTUNITY_CATEGORY,
                    raw_interest,
                    field_label='Area of Interest / Category',
                    max_length=100,
                    required=True,
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('dashboard:volunteers')
        opp_id = request.POST.get('opportunity_id')
        if opp_id == '':
            app.opportunity = None
        elif opp_id and opp_id.isdigit():
            app.opportunity = VolunteerOpportunity.objects.filter(pk=int(opp_id)).first()
        app.skills_summary = request.POST.get('skills_summary', app.skills_summary).strip()
        start_d = parse_date(request.POST.get('available_start_date', '') or '')
        end_d = parse_date(request.POST.get('available_end_date', '') or '')
        if start_d:
            app.available_start_date = start_d
        if end_d:
            app.available_end_date = end_d
        app.needs_accommodation = request.POST.get('needs_accommodation') == 'on'
        if request.POST.get('status') in dict(VolunteerApplication.STATUS_CHOICES):
            app.status = request.POST.get('status')
        app.admin_notes = request.POST.get('admin_notes', app.admin_notes).strip()
        app.save()

        new_vals = {
            'full_name': app.full_name,
            'email': app.email,
            'phone': app.phone,
            'status': app.status,
            'applicant_type': app.applicant_type,
        }
        AuditLog.log(
            'VOLUNTEER_UPDATED',
            actor=request.user,
            target_model='VolunteerApplication',
            target_id=app.pk,
            details=f'Edited volunteer application {app.reference_no} ({app.full_name})',
            request=request,
            old_values=old_vals,
            new_values=new_vals,
        )
        messages.success(request, f'Volunteer record for "{app.full_name}" updated.')
    return redirect('dashboard:volunteers')


@admin_required
def volunteer_application_delete_view(request, application_id):
    """Soft-delete a VolunteerApplication to the Trash / Archive."""
    _require_delete(request.user, 'people')
    if request.method == 'POST':
        app = get_object_or_404(VolunteerApplication, pk=application_id)
        app.soft_delete(actor=request.user)
        AuditLog.log(
            'VOLUNTEER_ARCHIVED_TO_TRASH',
            actor=request.user,
            target_model='VolunteerApplication',
            target_id=app.pk,
            details=f'Moved volunteer {app.reference_no} ({app.full_name}) to Trash',
            request=request,
            old_values={'is_deleted': False, 'full_name': app.full_name},
            new_values={'is_deleted': True},
        )
        messages.warning(request, f'Volunteer "{app.full_name}" moved to Trash & Archive.')
    return redirect('dashboard:volunteers')


@admin_required
def volunteer_opportunity_edit_view(request, opp_id):
    """Edit an existing VolunteerOpportunity."""
    _require_edit(request.user, 'people')
    opp = get_object_or_404(VolunteerOpportunity, pk=opp_id)
    if request.method == 'POST':
        old_title = opp.title
        title_val = request.POST.get('title', opp.title).strip()
        if not title_val:
            messages.error(request, 'Role Title is required.')
            return redirect('dashboard:volunteers')
        opp.title = title_val
        raw_category = request.POST.get('category')
        if raw_category is not None and raw_category.strip():
            try:
                opp.category = normalize_typed_value(
                    TypedOption.SCOPE_OPPORTUNITY_CATEGORY,
                    raw_category,
                    field_label='Opportunity Category / Type',
                    max_length=100,
                    required=True,
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('dashboard:volunteers')
        opp.location = request.POST.get('location', opp.location).strip() or 'Kisii County, Kenya (On-site or Hybrid)'
        opp.time_commitment = request.POST.get('time_commitment', opp.time_commitment).strip() or '5-10 hours / week'
        opp.description = sanitize_rich_text(request.POST.get('description', opp.description))
        if 'responsibilities' in request.POST:
            opp.responsibilities = sanitize_rich_text(request.POST.get('responsibilities', ''))
        opp.requirements = sanitize_rich_text(request.POST.get('requirements', opp.requirements))
        if 'order' in request.POST and str(request.POST.get('order', '')).isdigit():
            opp.order = int(request.POST.get('order'))
        opp.is_active = request.POST.get('is_active') == 'on'
        opp.save()
        from core.taxonomy import invalidate_scope_suggestions_cache
        invalidate_scope_suggestions_cache(TypedOption.SCOPE_OPPORTUNITY_CATEGORY)
        AuditLog.log(
            'VOLUNTEER_OPPORTUNITY_UPDATED',
            actor=request.user,
            target_model='VolunteerOpportunity',
            target_id=opp.pk,
            details=f'Updated volunteer opportunity "{opp.title}"',
            request=request,
            old_values={'title': old_title},
            new_values={'title': opp.title, 'category': opp.category, 'is_active': opp.is_active},
        )
        messages.success(request, f'Opportunity "{opp.title}" updated.')
    return redirect('dashboard:volunteers')


@admin_required
def volunteer_opportunity_delete_view(request, opp_id):
    """Delete a VolunteerOpportunity."""
    _require_delete(request.user, 'people')
    if request.method == 'POST':
        opp = get_object_or_404(VolunteerOpportunity, pk=opp_id)
        title = opp.title
        opp.delete()
        AuditLog.log(
            'VOLUNTEER_OPPORTUNITY_DELETED',
            actor=request.user,
            target_model='VolunteerOpportunity',
            target_id=opp_id,
            details=f'Deleted volunteer opportunity "{title}"',
            request=request,
            old_values={'title': title},
        )
        messages.warning(request, f'Opportunity "{title}" deleted.')
    return redirect('dashboard:volunteers')


# ==========================================
# 4. STUDENTS / TRAINEES CRUD, BULK DELETE & COHORTS
# ==========================================
@admin_required
def trainee_application_edit_view(request, application_id):
    """Edit all fields of a TraineeApplication."""
    _require_edit(request.user, 'people')
    app = get_object_or_404(TraineeApplication, pk=application_id)
    if request.method == 'POST':
        old_vals = {
            'full_name': app.full_name,
            'email': app.email,
            'phone_whatsapp': app.phone_whatsapp,
            'status': app.status,
            'program_id': app.program_id,
            'cohort_id': app.cohort_id,
        }
        app.full_name = request.POST.get('full_name', app.full_name).strip()
        app.email = request.POST.get('email', app.email).strip()
        app.phone_whatsapp = request.POST.get('phone_whatsapp', app.phone_whatsapp).strip()
        try:
            app.age = int(request.POST.get('age', app.age))
        except ValueError:
            pass
        if request.POST.get('gender') in dict(TraineeApplication.GENDER_CHOICES):
            app.gender = request.POST.get('gender')
        app.sub_county_ward = request.POST.get('sub_county_ward', app.sub_county_ward).strip()
        app.guardian_name_contact = request.POST.get('guardian_name_contact', app.guardian_name_contact).strip()
        prog_id = request.POST.get('program_id')
        if prog_id and prog_id.isdigit():
            prog = Program.objects.filter(pk=int(prog_id)).first()
            if prog:
                app.program = prog
        cohort_id = request.POST.get('cohort_id')
        if cohort_id == '':
            app.cohort = None
        elif cohort_id and cohort_id.isdigit():
            app.cohort = Cohort.objects.filter(pk=int(cohort_id)).first()
        app.education_background = request.POST.get('education_background', app.education_background).strip()
        app.motivation_statement = request.POST.get('motivation_statement', app.motivation_statement).strip()
        app.has_computer_access = request.POST.get('has_computer_access') == 'on'
        if request.POST.get('status') in dict(TraineeApplication.STATUS_CHOICES):
            app.status = request.POST.get('status')
        app.admin_feedback = request.POST.get('admin_feedback', app.admin_feedback).strip()
        app.save()

        new_vals = {
            'full_name': app.full_name,
            'email': app.email,
            'phone_whatsapp': app.phone_whatsapp,
            'status': app.status,
            'program_id': app.program_id,
            'cohort_id': app.cohort_id,
        }
        AuditLog.log(
            'TRAINEE_UPDATED',
            actor=request.user,
            target_model='TraineeApplication',
            target_id=app.pk,
            details=f'Updated trainee application {app.reference_no} ({app.full_name})',
            request=request,
            old_values=old_vals,
            new_values=new_vals,
        )
        messages.success(request, f'Student/trainee record for "{app.full_name}" updated.')
        if request.POST.get('next') == 'detail':
            return redirect('dashboard:admissions_detail', application_id=app.pk)
    return redirect('dashboard:admissions')


@admin_required
def trainee_application_delete_view(request, application_id):
    """Soft-delete a single TraineeApplication to the Trash / Archive."""
    _require_delete(request.user, 'people')
    if request.method == 'POST':
        app = get_object_or_404(TraineeApplication, pk=application_id)
        app.soft_delete(actor=request.user)
        AuditLog.log(
            'TRAINEE_ARCHIVED_TO_TRASH',
            actor=request.user,
            target_model='TraineeApplication',
            target_id=app.pk,
            details=f'Moved trainee {app.reference_no} ({app.full_name}) to Trash',
            request=request,
            old_values={'is_deleted': False, 'full_name': app.full_name},
            new_values={'is_deleted': True},
        )
        messages.warning(request, f'Student/trainee "{app.full_name}" moved to Trash & Archive.')
    return redirect('dashboard:admissions')


@admin_required
def trainee_bulk_action_view(request):
    """Bulk status change or bulk soft-delete of selected TraineeApplication records."""
    if request.method == 'POST':
        bulk_action = request.POST.get('bulk_action') or request.POST.get('action', 'bulk_delete')
        selected_ids = request.POST.getlist('selected_applications') or request.POST.getlist('selected_ids')
        if not selected_ids:
            messages.warning(request, 'Please select at least one student/trainee record.')
            return redirect('dashboard:admissions')

        qs = TraineeApplication.objects.filter(pk__in=selected_ids, is_deleted=False)
        count = qs.count()

        if bulk_action == 'bulk_delete':
            _require_delete(request.user, 'people')
            names = list(qs.values_list('full_name', flat=True))
            now = timezone.now()
            qs.update(is_deleted=True, deleted_at=now, deleted_by=request.user)
            AuditLog.log(
                'TRAINEES_BULK_ARCHIVED_TO_TRASH',
                actor=request.user,
                target_model='TraineeApplication',
                target_id=','.join(str(i) for i in selected_ids),
                details=f'Bulk moved {count} student/trainee record(s) to Trash: {", ".join(names[:10])}',
                request=request,
                old_values={'ids': selected_ids, 'count': count},
                new_values={'is_deleted': True},
            )
            messages.warning(request, f'{count} student/trainee record(s) moved to Trash & Archive.')
        elif bulk_action in dict(TraineeApplication.STATUS_CHOICES):
            _require_edit(request.user, 'people')
            apps_list = list(qs.select_related('cohort', 'program', 'user'))
            qs.update(status=bulk_action, reviewed_at=timezone.now(), reviewed_by=request.user)
            from accounts.services import sync_cohort_seat_count
            for c_obj in {a.cohort for a in apps_list if a.cohort}:
                sync_cohort_seat_count(c_obj)
            AuditLog.log(
                'TRAINEES_BULK_STATUS_CHANGED',
                actor=request.user,
                target_model='TraineeApplication',
                target_id=','.join(str(i) for i in selected_ids),
                details=f'Bulk updated {count} student/trainee record(s) to status: {bulk_action}',
                request=request,
                new_values={'status': bulk_action, 'count': count},
            )
            messages.success(request, f'{count} student/trainee record(s) updated to {bulk_action.title()}.')
    return redirect('dashboard:admissions')


@admin_required
def cohort_edit_view(request, cohort_id):
    """Edit an existing Cohort."""
    _require_edit(request.user, 'people')
    cohort = get_object_or_404(Cohort, pk=cohort_id)
    if request.method == 'POST':
        old_name = cohort.name
        cohort.name = request.POST.get('name', cohort.name).strip()
        prog_id = request.POST.get('program_id') or request.POST.get('program')
        if prog_id and str(prog_id).isdigit():
            prog = Program.objects.filter(pk=int(prog_id)).first()
            if prog:
                cohort.program = prog
        sd = parse_date(request.POST.get('start_date', '') or '')
        ed = parse_date(request.POST.get('end_date', '') or '')
        od = parse_date(request.POST.get('application_opens_date', '') or '')
        ad = parse_date(request.POST.get('application_deadline', '') or '')
        if sd:
            cohort.start_date = sd
        if ed:
            cohort.end_date = ed
        if 'application_opens_date' in request.POST:
            cohort.application_opens_date = od
        if 'application_deadline' in request.POST:
            cohort.application_deadline = ad
        try:
            cohort.capacity = max(1, int(request.POST.get('capacity', cohort.capacity)))
        except (TypeError, ValueError):
            pass
        if request.POST.get('status') in dict(Cohort.STATUS_CHOICES):
            cohort.status = request.POST.get('status')
        if 'notes' in request.POST:
            cohort.notes = sanitize_rich_text(request.POST.get('notes', cohort.notes))
        if '_cohort_visibility_controls_present' in request.POST or 'is_active' in request.POST:
            raw_active = str(request.POST.get('is_active', '')).lower()
            cohort.is_active = raw_active in ('on', 'true', '1', 'yes')
        cohort.save()
        AuditLog.log(
            'COHORT_UPDATED',
            actor=request.user,
            target_model='Cohort',
            target_id=cohort.pk,
            details=f'Updated cohort "{cohort.name}" (status={cohort.status}, is_active={cohort.is_active})',
            request=request,
            old_values={'name': old_name},
            new_values={'name': cohort.name, 'status': cohort.status, 'is_active': cohort.is_active},
        )
        messages.success(request, f'Cohort "{cohort.name}" updated.')
    return redirect('dashboard:admissions')


@admin_required
def cohort_delete_view(request, cohort_id):
    """Delete a Cohort."""
    _require_delete(request.user, 'people')
    if request.method == 'POST':
        cohort = get_object_or_404(Cohort, pk=cohort_id)
        name = cohort.name
        cohort.delete()
        AuditLog.log(
            'COHORT_DELETED',
            actor=request.user,
            target_model='Cohort',
            target_id=cohort_id,
            details=f'Deleted cohort "{name}"',
            request=request,
            old_values={'name': name},
        )
        messages.warning(request, f'Cohort "{name}" deleted.')
    return redirect('dashboard:admissions')


# ==========================================
# 5. DONATIONS EDIT, ARCHIVE & TRANSPARENCY EDIT
# ==========================================
@admin_required
def donation_edit_view(request, donation_id):
    """Edit donor metadata on a Donation record (never marks payment as paid without callback/reconciliation)."""
    _require_edit(request.user, 'donations')
    donation = get_object_or_404(Donation, pk=donation_id)
    if request.method == 'POST':
        old_vals = {
            'donor_name': donation.donor_name,
            'donor_email': donation.donor_email,
            'donor_country': donation.donor_country,
            'mpesa_phone': donation.mpesa_phone,
            'dedicated_program_id': donation.dedicated_program_id,
        }
        donation.donor_name = request.POST.get('donor_name', donation.donor_name).strip()
        donation.donor_email = request.POST.get('donor_email', donation.donor_email).strip()
        donation.donor_country = request.POST.get('donor_country', donation.donor_country).strip()
        donation.mpesa_phone = request.POST.get('mpesa_phone', donation.mpesa_phone).strip()
        donation.donor_message = request.POST.get('donor_message', donation.donor_message).strip()
        if 'reconciliation_reason' in request.POST:
            donation.reconciliation_reason = request.POST.get('reconciliation_reason', donation.reconciliation_reason).strip()
        prog_id = request.POST.get('dedicated_program_id') if 'dedicated_program_id' in request.POST else request.POST.get('dedicated_program')
        if prog_id == '':
            donation.dedicated_program = None
        elif prog_id and str(prog_id).isdigit():
            donation.dedicated_program = Program.objects.filter(pk=int(prog_id)).first()
        donation.save()
        new_vals = {
            'donor_name': donation.donor_name,
            'donor_email': donation.donor_email,
            'donor_country': donation.donor_country,
            'mpesa_phone': donation.mpesa_phone,
            'dedicated_program_id': donation.dedicated_program_id,
        }
        AuditLog.log(
            'DONATION_METADATA_UPDATED',
            actor=request.user,
            target_model='Donation',
            target_id=donation.pk,
            details=f'Updated donor details for {donation.transaction_reference}',
            request=request,
            old_values=old_vals,
            new_values=new_vals,
        )
        messages.success(request, f'Donation record {donation.transaction_reference} updated.')
    return redirect('dashboard:donations')


@admin_required
def donation_delete_view(request, donation_id):
    """Soft-delete / archive a Donation record to Trash."""
    _require_delete(request.user, 'donations')
    if request.method == 'POST':
        donation = get_object_or_404(Donation, pk=donation_id)
        donation.soft_delete(actor=request.user)
        AuditLog.log(
            'DONATION_ARCHIVED_TO_TRASH',
            actor=request.user,
            target_model='Donation',
            target_id=donation.pk,
            details=f'Archived donation {donation.transaction_reference} ({donation.donor_name}) to Trash',
            request=request,
            old_values={'is_deleted': False, 'transaction_reference': donation.transaction_reference},
            new_values={'is_deleted': True},
        )
        messages.warning(request, f'Donation {donation.transaction_reference} archived to Trash.')
    return redirect('dashboard:donations')


@admin_required
def transparency_doc_edit_view(request, doc_id):
    """Edit a TransparencyDocument."""
    _require_edit(request.user, 'donations')
    doc = get_object_or_404(TransparencyDocument, pk=doc_id)
    if request.method == 'POST':
        old_title = doc.title
        doc.title = request.POST.get('title', doc.title).strip()
        raw_doc_type = request.POST.get('doc_type')
        if raw_doc_type is not None and raw_doc_type.strip():
            try:
                doc.doc_type = normalize_typed_value(
                    TypedOption.SCOPE_DOCUMENT_CATEGORY,
                    raw_doc_type,
                    field_label='Transparency Document Category',
                    max_length=100,
                    required=True,
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('dashboard:donations')
        try:
            doc.fiscal_year = int(request.POST.get('fiscal_year', doc.fiscal_year))
        except ValueError:
            pass
        summary_val = request.POST.get('summary') or request.POST.get('description')
        if summary_val is not None:
            doc.summary = sanitize_rich_text(summary_val)
        if request.FILES.get('file'):
            doc.file = request.FILES.get('file')
        if 'is_active' in request.POST or 'is_published' in request.POST:
            doc.is_active = (request.POST.get('is_active') == 'on') or (request.POST.get('is_published') == 'on')
        doc.save()
        AuditLog.log(
            'TRANSPARENCY_DOC_UPDATED',
            actor=request.user,
            target_model='TransparencyDocument',
            target_id=doc.pk,
            details=f'Updated transparency document "{doc.title}"',
            request=request,
            old_values={'title': old_title},
            new_values={'title': doc.title},
        )
        messages.success(request, f'Transparency document "{doc.title}" updated.')
    return redirect('dashboard:donations')


# ==========================================
# 6. TRASH / ARCHIVE CENTER (RESTORE & PERMANENT DELETE)
# ==========================================
@admin_required
def trash_center_view(request):
    """
    Trash & Archive Center for soft-deleted people, partnership, money, and taxonomy records
    (Volunteers, Students/Trainees, Donations, Partnership Proposals, and Categories & Types).
    Supports Restore and Super-Admin-only Permanent Delete (requiring typing 'DELETE').
    """
    from core.taxonomy import (
        invalidate_scope_suggestions_cache,
        restore_typed_option,
    )

    deleted_volunteers = VolunteerApplication.objects.filter(is_deleted=True).order_by('-deleted_at')
    deleted_trainees = TraineeApplication.objects.filter(is_deleted=True).order_by('-deleted_at')
    deleted_donations = Donation.objects.filter(is_deleted=True).order_by('-deleted_at')
    deleted_proposals = PartnershipProposal.objects.filter(is_deleted=True).order_by('-deleted_at')
    deleted_typed_options = TypedOption.objects.filter(is_deleted=True).select_related('deleted_by').order_by('-deleted_at')

    if request.method == 'POST':
        action = request.POST.get('action')
        item_type = request.POST.get('item_type') or request.POST.get('record_type')
        item_id = (request.POST.get('item_id') or request.POST.get('record_id') or '').strip()

        model_map = {
            'volunteer': VolunteerApplication,
            'trainee': TraineeApplication,
            'donation': Donation,
            'proposal': PartnershipProposal,
            'partnership_proposal': PartnershipProposal,
            'typed_option': TypedOption,
        }
        model_cls = model_map.get(item_type)
        if not model_cls or not item_id.isdigit():
            messages.error(request, 'Invalid trash item specified.')
            return redirect('dashboard:trash')

        obj = model_cls.objects.filter(pk=int(item_id), is_deleted=True).first()
        if not obj:
            messages.warning(request, 'That trash item was already restored or permanently deleted.')
            return redirect('dashboard:trash')
        label = str(obj)

        if action == 'restore':
            if item_type == 'typed_option':
                if not user_can_manage_categories(request.user):
                    raise PermissionDenied('You do not have permission to restore deleted categories & types.')
                try:
                    restore_typed_option(obj, actor=request.user, request=request)
                    messages.success(request, f'Restored "{label}" back to active records.')
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                return redirect('dashboard:trash')
            elif item_type == 'donation':
                _require_edit(request.user, 'donations')
            elif item_type in ('proposal', 'partnership_proposal'):
                _require_edit(request.user, 'partnerships')
            else:
                _require_edit(request.user, 'people')

            obj.restore()

            AuditLog.log(
                'TRASH_ITEM_RESTORED',
                actor=request.user,
                target_model=model_cls.__name__,
                target_id=item_id,
                details=f'Restored {model_cls.__name__} from Trash: {label}',
                request=request,
                old_values={'is_deleted': True},
                new_values={'is_deleted': False},
            )
            messages.success(request, f'Restored "{label}" back to active records.')
            return redirect('dashboard:trash')

        elif action == 'permanent_delete':
            _require_superadmin(request.user)
            confirm_word = request.POST.get('confirm_word', '').strip()
            if confirm_word != 'DELETE':
                messages.error(
                    request,
                    'Permanent deletion blocked: you must type the exact confirmation word DELETE.',
                )
                return redirect('dashboard:trash')

            scope_to_clear = obj.scope if isinstance(obj, TypedOption) else None
            obj.delete()
            if scope_to_clear:
                invalidate_scope_suggestions_cache(scope_to_clear)
            AuditLog.log(
                'TRASH_ITEM_PERMANENTLY_DELETED',
                actor=request.user,
                target_model=model_cls.__name__,
                target_id=item_id,
                details=f'Permanently deleted {model_cls.__name__}: {label}',
                request=request,
                old_values={'record': label},
            )
            messages.warning(request, f'Permanently deleted "{label}".')
            return redirect('dashboard:trash')

    return render(
        request,
        'dashboard/trash.html',
        {
            'page_title': 'Trash & Archive Center',
            'deleted_volunteers': deleted_volunteers,
            'deleted_trainees': deleted_trainees,
            'deleted_donations': deleted_donations,
            'deleted_proposals': deleted_proposals,
            'deleted_typed_options': deleted_typed_options,
        },
    )


# ==========================================
# 7. NOTIFICATIONS CRUD (SINGLE, SELECTED, ALL READ, ALL)
# ==========================================
@admin_required
def notifications_manage_action_view(request):
    """Super Admin / authorized admin actions to edit or delete notifications."""
    if request.method != 'POST':
        return redirect('dashboard:notifications')

    op = request.POST.get('notif_action') or request.POST.get('action', '')
    if op in ('edit_notification', 'edit'):
        _require_edit(request.user, 'general')
        notif_id = request.POST.get('notification_id') or request.POST.get('id')
        notif = get_object_or_404(Notification, pk=notif_id)
        old_vals = {'title': notif.title, 'message': notif.message}
        notif.title = request.POST.get('title', notif.title).strip()
        notif.message = request.POST.get('message', notif.message).strip()
        notif.link_url = request.POST.get('link_url', notif.link_url).strip()
        if request.POST.get('notification_type') in dict(Notification.TYPE_CHOICES):
            notif.notification_type = request.POST.get('notification_type')
        notif.save()
        AuditLog.log(
            'NOTIFICATION_UPDATED',
            actor=request.user,
            target_model='Notification',
            target_id=notif.pk,
            details=f'Updated notification "{notif.title}"',
            request=request,
            old_values=old_vals,
            new_values={'title': notif.title, 'message': notif.message},
        )
        messages.success(request, f'Notification "{notif.title}" updated.')

    elif op == 'delete_single':
        _require_delete(request.user, 'general')
        notif_id = request.POST.get('notification_id') or request.POST.get('id')
        notif = get_object_or_404(Notification, pk=notif_id)
        title = notif.title
        notif.delete()
        AuditLog.log(
            'NOTIFICATION_DELETED',
            actor=request.user,
            target_model='Notification',
            target_id=notif_id,
            details=f'Deleted notification "{title}"',
            request=request,
        )
        messages.warning(request, f'Notification "{title}" deleted.')

    elif op == 'delete_selected':
        _require_delete(request.user, 'general')
        ids = request.POST.getlist('selected_notifications') or request.POST.getlist('selected_ids')
        if ids:
            count = Notification.objects.filter(pk__in=ids).delete()[0]
            AuditLog.log(
                'NOTIFICATIONS_BULK_DELETED',
                actor=request.user,
                target_model='Notification',
                target_id=','.join(str(i) for i in ids),
                details=f'Deleted {count} selected notification(s)',
                request=request,
            )
            messages.warning(request, f'Deleted {count} selected notification(s).')

    elif op in ('delete_all_read', 'delete_read'):
        _require_delete(request.user, 'general')
        count = Notification.objects.filter(is_read=True).delete()[0]
        AuditLog.log(
            'NOTIFICATIONS_READ_CLEARED',
            actor=request.user,
            target_model='Notification',
            details=f'Deleted {count} read notification(s)',
            request=request,
        )
        messages.warning(request, f'Cleared {count} read notification(s).')

    elif op == 'delete_all':
        _require_superadmin(request.user)
        user_filter = request.POST.get('recipient_id', '').strip()
        qs = Notification.objects.all()
        if user_filter and user_filter.isdigit():
            qs = qs.filter(recipient_id=int(user_filter))
        count = qs.delete()[0]
        AuditLog.log(
            'NOTIFICATIONS_ALL_CLEARED',
            actor=request.user,
            target_model='Notification',
            details=f'Cleared {count} notification(s) across system',
            request=request,
        )
        messages.warning(request, f'Cleared {count} notification(s).')

    elif op == 'edit_contact_message':
        _require_edit(request.user, 'general')
        msg_id = request.POST.get('message_id') or request.POST.get('id')
        msg = get_object_or_404(ContactMessage, pk=msg_id)
        old_vals = {'name': msg.name, 'email': msg.email, 'subject': msg.subject, 'message': msg.message}
        msg.name = request.POST.get('name', msg.name).strip()
        msg.email = request.POST.get('email', msg.email).strip()
        msg.subject = request.POST.get('subject', msg.subject).strip()
        msg.message = request.POST.get('message', msg.message).strip()
        if 'is_read' in request.POST:
            msg.is_read = request.POST.get('is_read') in ('on', 'true', '1')
        if 'is_archived' in request.POST:
            msg.is_archived = request.POST.get('is_archived') in ('on', 'true', '1')
        msg.save()
        AuditLog.log(
            'CONTACT_MESSAGE_UPDATED',
            actor=request.user,
            target_model='ContactMessage',
            target_id=msg.pk,
            details=f'Updated contact message #{msg.pk} from {msg.name}',
            request=request,
            old_values=old_vals,
            new_values={'name': msg.name, 'email': msg.email, 'subject': msg.subject},
        )
        messages.success(request, f'Contact message from "{msg.name}" updated.')

    elif op == 'delete_contact_message':
        _require_delete(request.user, 'general')
        msg_id = request.POST.get('message_id') or request.POST.get('id')
        msg = get_object_or_404(ContactMessage, pk=msg_id)
        sender = f'{msg.name} ({msg.email})'
        msg.delete()
        AuditLog.log(
            'CONTACT_MESSAGE_DELETED',
            actor=request.user,
            target_model='ContactMessage',
            target_id=msg_id,
            details=f'Deleted contact message from {sender}',
            request=request,
        )
        messages.warning(request, f'Contact message from "{sender}" deleted.')

    return redirect('dashboard:notifications')


# ==========================================
# 8. AUDIT LOG EXPORT & PROTECTED PURGE
# ==========================================
def _filtered_audit_queryset(request):
    query = request.GET.get('q', '').strip()
    action_filter = request.GET.get('action_type', '').strip()
    actor_filter = request.GET.get('actor', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()

    qs = AuditLog.objects.select_related('actor').order_by('-timestamp')
    if query:
        qs = qs.filter(
            Q(details__icontains=query)
            | Q(action__icontains=query)
            | Q(target_id__icontains=query)
            | Q(ip_address__icontains=query)
        )
    if action_filter:
        qs = qs.filter(action=action_filter)
    if actor_filter and actor_filter.isdigit():
        qs = qs.filter(actor_id=int(actor_filter))
    if date_from:
        qs = qs.filter(timestamp__date__gte=date_from)
    if date_to:
        qs = qs.filter(timestamp__date__lte=date_to)
    return qs


@admin_required
def audit_export_csv_view(request):
    """Export filtered AuditLog entries to CSV."""
    qs = _filtered_audit_queryset(request)
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bohn_audit_logs.csv"'
    writer = csv.writer(response)
    writer.writerow(['ID', 'Timestamp', 'Actor', 'Action', 'Target Model', 'Target ID', 'Details', 'IP Address', 'Protected'])
    for log in qs:
        writer.writerow([
            log.id,
            log.timestamp.strftime('%Y-%m-%d %H:%M:%S'),
            log.actor.username if log.actor else 'System',
            log.action,
            log.target_model,
            log.target_id,
            log.details,
            log.ip_address or '',
            'Yes' if log.is_protected else 'No',
        ])
    return response


@admin_required
def audit_purge_view(request):
    """
    Super Admin only: delete single, selected, or date-range audit log entries.
    Every purge writes a new, undeletable `AUDIT_LOG_PURGED` (`is_protected=True`) entry
    recording who purged, when, how many entries, and the date range.
    """
    _require_superadmin(request.user)
    if request.method != 'POST':
        return redirect('dashboard:audit')

    purge_mode = request.POST.get('purge_mode') or request.POST.get('action', '')
    deletable_qs = AuditLog.objects.filter(is_protected=False).exclude(action='AUDIT_LOG_PURGED')
    range_desc = ''

    if purge_mode in ('single', 'delete_single'):
        log_id = request.POST.get('log_id', '')
        target_qs = deletable_qs.filter(pk=log_id)
        range_desc = f'single entry #{log_id}'
    elif purge_mode in ('selected', 'delete_selected'):
        selected_ids = request.POST.getlist('selected_logs') or request.POST.getlist('selected_ids')
        target_qs = deletable_qs.filter(pk__in=selected_ids)
        range_desc = f'selected IDs ({", ".join(str(i) for i in selected_ids[:15])})'
    elif purge_mode in ('date_range', 'delete_range'):
        d_from = request.POST.get('date_from', '').strip()
        d_to = request.POST.get('date_to', '').strip()
        if not d_from and not d_to:
            messages.error(request, 'Please specify a start or end date for date-range log purging.')
            return redirect('dashboard:audit')
        target_qs = deletable_qs
        if d_from:
            target_qs = target_qs.filter(timestamp__date__gte=d_from)
        if d_to:
            target_qs = target_qs.filter(timestamp__date__lte=d_to)
        range_desc = f'date range {d_from or "beginning"} to {d_to or "now"}'
    else:
        messages.error(request, 'Invalid audit log purge mode.')
        return redirect('dashboard:audit')

    purged_count = target_qs.count()
    if purged_count == 0:
        messages.info(request, 'No deletable audit log entries matched your selection (protected purge logs cannot be deleted).')
        return redirect('dashboard:audit')

    # Perform deletion on non-protected queryset
    target_qs.delete()

    # Always write an undeletable AUDIT_LOG_PURGED record
    AuditLog.log(
        'AUDIT_LOG_PURGED',
        actor=request.user,
        target_model='AuditLog',
        target_id=purge_mode,
        details=(
            f'Super Admin {request.user.username} purged {purged_count} audit log entry/entries '
            f'({range_desc}) at {timezone.now().strftime("%Y-%m-%d %H:%M:%S %Z")}.'
        ),
        request=request,
        old_values={'purged_count': purged_count, 'range': range_desc},
        is_protected=True,
    )
    messages.warning(
        request,
        f'Purged {purged_count} audit log entry/entries. An undeletable AUDIT_LOG_PURGED record has been logged.',
    )
    return redirect('dashboard:audit')


# ==========================================
# 9. GUIDED STORIES, SUBMISSIONS, NEWS, FAQS, PAGES & HOMEPAGE CRUD
# ==========================================
@admin_required
def story_save_view(request, story_id=None):
    """Create or update a Story using the plain-English Guided Story Form."""
    _require_edit(request.user, 'content')
    if request.method != 'POST':
        return redirect('dashboard:content')

    story = get_object_or_404(Story, pk=story_id) if story_id else Story()
    is_new = story.pk is None

    title = request.POST.get('title', story.title or '').strip()
    summary = request.POST.get('summary', story.summary or '').strip()
    content_raw = request.POST.get('content', story.content or '').strip()
    if not title or not content_raw:
        messages.error(request, 'Please provide both a Story Title and The Story text.')
        return redirect('dashboard:content')

    story.title = title
    if is_new or not story.slug:
        base_slug = slugify(title)[:60] or 'impact-story'
        slug = base_slug
        idx = 2
        while Story.objects.filter(slug=slug).exclude(pk=story.pk).exists():
            slug = f'{base_slug}-{idx}'
            idx += 1
        story.slug = slug

    story.author = request.POST.get('author', story.author or request.user.get_full_name() or request.user.username).strip()
    story.summary = summary[:300] if summary else title
    story.before_situation = sanitize_rich_text(request.POST.get('before_situation', ''))
    story.after_outcome = sanitize_rich_text(request.POST.get('after_outcome', ''))
    story.content = sanitize_rich_text(content_raw)
    story.location = request.POST.get('location', story.location or 'Kisii County, Kenya').strip()
    story.consent_given = request.POST.get('consent_given') == 'on'
    story.consent_name = request.POST.get('consent_name', story.consent_name or '').strip()
    story.is_featured = request.POST.get('is_featured') == 'on'

    cat_id = request.POST.get('category_id')
    if cat_id == '':
        story.category = None
    elif cat_id and cat_id.isdigit():
        story.category = Category.objects.filter(pk=int(cat_id)).first()

    prog_id = request.POST.get('program_id')
    if prog_id == '':
        story.program = None
    elif prog_id and prog_id.isdigit():
        story.program = Program.objects.filter(pk=int(prog_id)).first()

    status_val = request.POST.get('status', Story.STATUS_PUBLISHED)
    if status_val in dict(Story.STATUS_CHOICES):
        story.status = status_val

    sched_str = request.POST.get('scheduled_at', '').strip()
    if sched_str:
        dt = parse_datetime(sched_str)
        if dt:
            if timezone.is_naive(dt):
                dt = timezone.make_aware(dt)
            story.scheduled_at = dt

    if request.FILES.get('cover_image'):
        story.cover_image = request.FILES.get('cover_image')

    story.save()
    AuditLog.log(
        'STORY_CREATED' if is_new else 'STORY_UPDATED',
        actor=request.user,
        target_model='Story',
        target_id=story.pk,
        details=f'{"Created" if is_new else "Updated"} story "{story.title}" ({story.get_status_display()})',
        request=request,
        new_values={'title': story.title, 'status': story.status},
    )
    messages.success(request, f'Story "{story.title}" saved ({story.get_status_display()}).')
    return redirect('dashboard:content')


@admin_required
def story_delete_view(request, story_id):
    """Delete a Story."""
    _require_delete(request.user, 'content')
    if request.method == 'POST':
        story = get_object_or_404(Story, pk=story_id)
        title = story.title
        story.delete()
        AuditLog.log(
            'STORY_DELETED',
            actor=request.user,
            target_model='Story',
            target_id=story_id,
            details=f'Deleted story "{title}"',
            request=request,
        )
        messages.warning(request, f'Story "{title}" deleted.')
    return redirect('dashboard:content')


@admin_required
def story_submission_action_view(request, submission_id):
    """Approve (convert to Story), edit, or delete a visitor StorySubmission."""
    sub = get_object_or_404(StorySubmission, pk=submission_id)
    if request.method == 'POST':
        op = request.POST.get('sub_action', '')
        if op == 'approve':
            _require_edit(request.user, 'content')
            sub.status = StorySubmission.STATUS_APPROVED
            sub.save(update_fields=['status'])
            base_slug = slugify(sub.title)[:60] or 'community-story'
            slug = base_slug
            idx = 2
            while Story.objects.filter(slug=slug).exists():
                slug = f'{base_slug}-{idx}'
                idx += 1
            story = Story.objects.create(
                title=sub.title,
                slug=slug,
                author=sub.name,
                category=sub.category,
                summary=sub.summary,
                content=sanitize_rich_text(sub.content),
                cover_image=sub.cover_image,
                status=Story.STATUS_PUBLISHED,
                consent_given=True,
                consent_name=sub.name,
            )
            AuditLog.log(
                'STORY_SUBMISSION_APPROVED',
                actor=request.user,
                target_model='StorySubmission',
                target_id=sub.pk,
                details=f'Approved visitor submission "{sub.title}" -> Story #{story.pk}',
                request=request,
            )
            messages.success(request, f'Submission "{sub.title}" approved and published as a story.')
        elif op == 'edit':
            _require_edit(request.user, 'content')
            sub.title = request.POST.get('title', sub.title).strip()
            sub.name = request.POST.get('name', sub.name).strip()
            sub.summary = request.POST.get('summary', sub.summary).strip()
            sub.content = sanitize_rich_text(request.POST.get('content', sub.content))
            sub.save()
            AuditLog.log(
                'STORY_SUBMISSION_UPDATED',
                actor=request.user,
                target_model='StorySubmission',
                target_id=sub.pk,
                details=f'Updated story submission "{sub.title}"',
                request=request,
            )
            messages.success(request, f'Submission "{sub.title}" updated.')
        elif op == 'delete':
            _require_delete(request.user, 'content')
            title = sub.title
            sub.delete()
            AuditLog.log(
                'STORY_SUBMISSION_DELETED',
                actor=request.user,
                target_model='StorySubmission',
                target_id=submission_id,
                details=f'Deleted story submission "{title}"',
                request=request,
            )
            messages.warning(request, f'Submission "{title}" deleted.')
    return redirect('dashboard:content')


@admin_required
def content_item_manage_view(request):
    """Edit or delete NewsEvent, FAQ, or ContentPage records."""
    if request.method != 'POST':
        return redirect('dashboard:content')

    item_type = request.POST.get('item_type', '')
    op = request.POST.get('op', '')
    item_id = request.POST.get('item_id', '')

    if item_type == 'news':
        news = get_object_or_404(NewsEvent, pk=item_id)
        if op == 'edit':
            _require_edit(request.user, 'content')
            news.title = request.POST.get('title', news.title).strip()
            raw_news_cat = request.POST.get('category')
            if raw_news_cat is not None and raw_news_cat.strip():
                try:
                    news.category = normalize_typed_value(
                        TypedOption.SCOPE_NEWS_CATEGORY,
                        raw_news_cat,
                        field_label='News & Event Category',
                        max_length=100,
                        required=True,
                    )
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                    return redirect('dashboard:content')
            news.summary = request.POST.get('summary', news.summary).strip()
            news.content = sanitize_rich_text(request.POST.get('content', news.content))
            news.status = request.POST.get('status', news.status)
            if request.FILES.get('cover_image'):
                news.cover_image = request.FILES.get('cover_image')
            news.save()
            AuditLog.log('NEWS_EVENT_UPDATED', actor=request.user, target_model='NewsEvent', target_id=news.pk, details=f'Updated news "{news.title}"', request=request)
            messages.success(request, f'News/event "{news.title}" updated.')
        elif op == 'delete':
            _require_delete(request.user, 'content')
            title = news.title
            news.delete()
            AuditLog.log('NEWS_EVENT_DELETED', actor=request.user, target_model='NewsEvent', target_id=item_id, details=f'Deleted news "{title}"', request=request)
            messages.warning(request, f'News/event "{title}" deleted.')

    elif item_type == 'faq':
        faq = get_object_or_404(FAQ, pk=item_id)
        if op == 'edit':
            _require_edit(request.user, 'content')
            faq.question = request.POST.get('question', faq.question).strip()
            faq.answer = sanitize_rich_text(request.POST.get('answer', faq.answer))
            raw_faq_cat = request.POST.get('category')
            if raw_faq_cat is not None and raw_faq_cat.strip():
                try:
                    faq.category = normalize_typed_value(
                        TypedOption.SCOPE_FAQ_CATEGORY,
                        raw_faq_cat,
                        field_label='FAQ Category',
                        max_length=100,
                        required=True,
                    )
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                    return redirect('dashboard:content')
            faq.save()
            AuditLog.log('FAQ_UPDATED', actor=request.user, target_model='FAQ', target_id=faq.pk, details=f'Updated FAQ "{faq.question}"', request=request)
            messages.success(request, 'FAQ updated.')
        elif op == 'delete':
            _require_delete(request.user, 'content')
            q = faq.question
            faq.delete()
            AuditLog.log('FAQ_DELETED', actor=request.user, target_model='FAQ', target_id=item_id, details=f'Deleted FAQ "{q}"', request=request)
            messages.warning(request, 'FAQ deleted.')

    elif item_type == 'page':
        if op == 'create':
            _require_edit(request.user, 'content')
            title = request.POST.get('title', '').strip()
            slug = slugify(request.POST.get('slug', '') or title)[:50]
            content = sanitize_rich_text(request.POST.get('content', ''))
            meta_desc = request.POST.get('meta_description', '').strip()
            if title and slug:
                page, _ = ContentPage.objects.update_or_create(
                    slug=slug,
                    defaults={'title': title, 'content': content, 'meta_description': meta_desc},
                )
                AuditLog.log('PAGE_CREATED', actor=request.user, target_model='ContentPage', target_id=page.pk, details=f'Created/updated page "{title}"', request=request)
                messages.success(request, f'Page "{title}" saved.')
        elif op == 'delete':
            _require_delete(request.user, 'content')
            page = get_object_or_404(ContentPage, pk=item_id)
            title = page.title
            page.delete()
            AuditLog.log('PAGE_DELETED', actor=request.user, target_model='ContentPage', target_id=item_id, details=f'Deleted page "{title}"', request=request)
            messages.warning(request, f'Page "{title}" deleted.')

    return redirect('dashboard:content')


@admin_required
def home_item_manage_view(request):
    """
    Edit or delete HeroSlide, ImpactStat, Testimonial, TeamMember, or PartnerLogo.
    Supports both standard form POST redirects and per-item inline AJAX JSON updates
    so changing one item (e.g. a Team Member) saves immediately without reloading/resaving others.
    """
    if request.method != 'POST':
        return redirect('dashboard:home_settings')

    from django.core.exceptions import ValidationError
    from gallery.services import _inspect_and_validate_image
    from gallery.tasks import enqueue_model_image_variants

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'
    item_type = request.POST.get('item_type', '')
    op = request.POST.get('op') or request.POST.get('action', '')
    item_id = request.POST.get('item_id', '')

    def _done(msg, *, status='success', level='success', item_data=None, http_status=200):
        if is_ajax:
            payload = {'status': status, 'message': msg}
            if item_data is not None:
                payload['item'] = item_data
            return JsonResponse(payload, status=http_status)
        getattr(messages, level, messages.info)(request, msg)
        return redirect('dashboard:home_settings')

    if op == 'edit':
        _require_edit(request.user, 'content')
    elif op == 'delete':
        _require_delete(request.user, 'content')

    if item_type == 'slide':
        obj = get_object_or_404(HeroSlide, pk=item_id)
        if op == 'edit':
            new_title = request.POST.get('title', obj.title).strip()
            new_subtitle = request.POST.get('subtitle', obj.subtitle).strip()
            new_badge = request.POST.get('badge', obj.badge).strip()
            new_p_text = request.POST.get('primary_button_text', obj.primary_button_text).strip()
            new_p_url = request.POST.get('primary_button_url', obj.primary_button_url).strip()
            new_active = (request.POST.get('is_active') == 'on') if 'is_active' in request.POST else obj.is_active
            new_img = request.FILES.get('image')

            if new_img:
                try:
                    _inspect_and_validate_image(new_img)
                except ValidationError as exc:
                    return _done(' '.join(exc.messages), status='error', level='error', http_status=400)

            changed = []
            for fname, new_val in (
                ('title', new_title),
                ('subtitle', new_subtitle),
                ('badge', new_badge),
                ('primary_button_text', new_p_text),
                ('primary_button_url', new_p_url),
                ('is_active', new_active),
            ):
                if getattr(obj, fname) != new_val:
                    setattr(obj, fname, new_val)
                    changed.append(fname)
            if new_img:
                obj.image = new_img
                changed.append('image')

            if not changed:
                return _done(f'No changes made to hero slide "{obj.title}".', status='noop', level='info')

            obj.save(update_fields=changed)
            if new_img:
                enqueue_model_image_variants('core', 'HeroSlide', obj.pk)
            AuditLog.log('HERO_SLIDE_UPDATED', actor=request.user, target_model='HeroSlide', target_id=obj.pk, details=f'Updated slide "{obj.title}"', request=request)
            return _done(
                f'Hero slide "{obj.title}" updated.',
                item_data={
                    'id': obj.pk,
                    'title': obj.title,
                    'subtitle': obj.subtitle,
                    'badge': obj.badge,
                    'thumb_image_url': obj.thumb_image_url,
                },
            )
        elif op == 'delete':
            title = obj.title
            obj.delete()
            AuditLog.log('HERO_SLIDE_DELETED', actor=request.user, target_model='HeroSlide', target_id=item_id, details=f'Deleted slide "{title}"', request=request)
            return _done(f'Hero slide "{title}" deleted.', level='warning')

    elif item_type == 'stat':
        obj = get_object_or_404(ImpactStat, pk=item_id)
        if op == 'edit':
            new_label = request.POST.get('label', obj.label).strip()
            try:
                new_number = int(request.POST.get('number', obj.number))
            except ValueError:
                new_number = obj.number
            new_suffix = request.POST.get('suffix', obj.suffix).strip()
            new_icon = request.POST.get('icon', obj.icon).strip()
            changed = []
            for fname, new_val in (
                ('label', new_label),
                ('number', new_number),
                ('suffix', new_suffix),
                ('icon', new_icon),
            ):
                if getattr(obj, fname) != new_val:
                    setattr(obj, fname, new_val)
                    changed.append(fname)
            if not changed:
                return _done(f'No changes made to impact counter "{obj.label}".', status='noop', level='info')
            obj.save(update_fields=changed)
            AuditLog.log('IMPACT_STAT_UPDATED', actor=request.user, target_model='ImpactStat', target_id=obj.pk, details=f'Updated stat "{obj.label}"', request=request)
            return _done(
                f'Impact counter "{obj.label}" updated.',
                item_data={'id': obj.pk, 'label': obj.label, 'number': obj.number, 'suffix': obj.suffix, 'icon': obj.icon},
            )
        elif op == 'delete':
            label = obj.label
            obj.delete()
            AuditLog.log('IMPACT_STAT_DELETED', actor=request.user, target_model='ImpactStat', target_id=item_id, details=f'Deleted stat "{label}"', request=request)
            return _done(f'Impact counter "{label}" deleted.', level='warning')

    elif item_type == 'testimonial':
        obj = get_object_or_404(Testimonial, pk=item_id)
        if op == 'edit':
            new_name = request.POST.get('author_name', obj.author_name).strip()
            new_role = request.POST.get('author_role', obj.author_role).strip()
            new_quote = request.POST.get('quote', obj.quote).strip()
            new_photo = request.FILES.get('author_photo')
            if new_photo:
                try:
                    _inspect_and_validate_image(new_photo)
                except ValidationError as exc:
                    return _done(' '.join(exc.messages), status='error', level='error', http_status=400)
            changed = []
            for fname, new_val in (
                ('author_name', new_name),
                ('author_role', new_role),
                ('quote', new_quote),
            ):
                if getattr(obj, fname) != new_val:
                    setattr(obj, fname, new_val)
                    changed.append(fname)
            if new_photo:
                obj.author_photo = new_photo
                changed.append('author_photo')
            if not changed:
                return _done(f'No changes made to testimonial by "{obj.author_name}".', status='noop', level='info')
            obj.save(update_fields=changed)
            if new_photo:
                enqueue_model_image_variants('core', 'Testimonial', obj.pk)
            AuditLog.log('TESTIMONIAL_UPDATED', actor=request.user, target_model='Testimonial', target_id=obj.pk, details=f'Updated testimonial by {obj.author_name}', request=request)
            return _done(
                f'Testimonial by "{obj.author_name}" updated.',
                item_data={'id': obj.pk, 'author_name': obj.author_name, 'author_role': obj.author_role, 'quote': obj.quote},
            )
        elif op == 'delete':
            name = obj.author_name
            obj.delete()
            AuditLog.log('TESTIMONIAL_DELETED', actor=request.user, target_model='Testimonial', target_id=item_id, details=f'Deleted testimonial by {name}', request=request)
            return _done(f'Testimonial by "{name}" deleted.', level='warning')

    elif item_type == 'team':
        obj = get_object_or_404(TeamMember, pk=item_id)
        if op == 'edit':
            new_name = request.POST.get('name', obj.name).strip()
            new_role = (request.POST.get('role_title') or request.POST.get('role') or obj.role).strip()
            new_bio = request.POST.get('bio', obj.bio).strip()
            new_photo = request.FILES.get('photo')
            if not new_name or not new_role:
                return _done('Full Name and Role / Title are required.', status='error', level='error', http_status=400)
            if new_photo:
                try:
                    _inspect_and_validate_image(new_photo)
                except ValidationError as exc:
                    return _done(' '.join(exc.messages), status='error', level='error', http_status=400)
            changed = []
            for fname, new_val in (('name', new_name), ('role', new_role), ('bio', new_bio)):
                if getattr(obj, fname) != new_val:
                    setattr(obj, fname, new_val)
                    changed.append(fname)
            if new_photo:
                obj.photo = new_photo
                changed.append('photo')
            if not changed:
                return _done(f'No changes made to team member "{obj.name}".', status='noop', level='info')
            obj.save(update_fields=changed)
            if new_photo:
                enqueue_model_image_variants('core', 'TeamMember', obj.pk)
            AuditLog.log('TEAM_MEMBER_UPDATED', actor=request.user, target_model='TeamMember', target_id=obj.pk, details=f'Updated team member {obj.name}', request=request)
            return _done(
                f'Team member "{obj.name}" updated.',
                item_data={
                    'id': obj.pk,
                    'name': obj.name,
                    'role': obj.role,
                    'bio': obj.bio,
                    'display_photo_url': obj.display_photo_url,
                },
            )
        elif op == 'delete':
            name = obj.name
            obj.delete()
            AuditLog.log('TEAM_MEMBER_DELETED', actor=request.user, target_model='TeamMember', target_id=item_id, details=f'Deleted team member {name}', request=request)
            return _done(f'Team member "{name}" deleted.', level='warning')

    elif item_type in ('partner_logo', 'partner'):
        obj = get_object_or_404(PartnerLogo, pk=item_id)
        if op == 'edit':
            new_name = request.POST.get('name', obj.name).strip()
            new_url = request.POST.get('website_url', obj.website_url).strip()
            new_logo = request.FILES.get('logo')
            changed = []
            for fname, new_val in (('name', new_name), ('website_url', new_url)):
                if getattr(obj, fname) != new_val:
                    setattr(obj, fname, new_val)
                    changed.append(fname)
            if new_logo:
                obj.logo = new_logo
                changed.append('logo')
            if not changed:
                return _done(f'No changes made to partner "{obj.name}".', status='noop', level='info')
            obj.save(update_fields=changed)
            AuditLog.log('PARTNER_LOGO_UPDATED', actor=request.user, target_model='PartnerLogo', target_id=obj.pk, details=f'Updated partner logo {obj.name}', request=request)
            return _done(
                f'Partner "{obj.name}" updated.',
                item_data={'id': obj.pk, 'name': obj.name, 'website_url': obj.website_url},
            )
        elif op == 'delete':
            name = obj.name
            obj.delete()
            AuditLog.log('PARTNER_LOGO_DELETED', actor=request.user, target_model='PartnerLogo', target_id=item_id, details=f'Deleted partner logo {name}', request=request)
            return _done(f'Partner "{name}" deleted.', level='warning')

    return redirect('dashboard:home_settings')


# ==========================================
# 10. GALLERY ALBUM & PHOTO EDIT/DELETE + EMAIL LOG DELETE
# ==========================================
@admin_required
def gallery_item_manage_view(request):
    """Edit or delete Album or single MediaItem records."""
    if request.method != 'POST':
        return redirect('dashboard:gallery')

    from gallery.tasks import enqueue_media_variants, enqueue_model_image_variants

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'
    item_type = request.POST.get('item_type', '')
    op = request.POST.get('op') or request.POST.get('action', '')
    item_id = request.POST.get('item_id') or request.POST.get('album_id') or request.POST.get('media_id', '')

    if op in ('edit_album', 'delete_album'):
        item_type = 'album'
        op = 'edit' if op == 'edit_album' else 'delete'
    elif op in ('edit_media', 'delete_media', 'retry_media'):
        item_type = 'media'
        if op == 'edit_media':
            op = 'edit'
        elif op == 'delete_media':
            op = 'delete'
        else:
            op = 'retry'

    if item_type == 'album':
        album = get_object_or_404(Album, pk=item_id)
        if op == 'edit':
            _require_edit(request.user, 'content')
            new_title = request.POST.get('title', album.title).strip()
            new_loc = request.POST.get('location', album.location).strip()
            new_desc = request.POST.get('description', album.description).strip()
            new_vis = request.POST.get('visibility', album.visibility)
            raw_album_cat = request.POST.get('category')
            new_cat = album.category
            if raw_album_cat is not None and raw_album_cat.strip():
                try:
                    new_cat = normalize_typed_value(
                        TypedOption.SCOPE_GALLERY_CATEGORY,
                        raw_album_cat,
                        field_label='Gallery Album Category',
                        max_length=100,
                        required=True,
                    )
                except ValidationError as exc:
                    messages.error(request, exc.messages[0])
                    return redirect('dashboard:album_manage', album_id=album.pk)
            new_cover = request.FILES.get('cover_image')
            changed = []
            for fname, new_val in (
                ('title', new_title),
                ('category', new_cat),
                ('location', new_loc),
                ('description', new_desc),
                ('visibility', new_vis),
            ):
                if getattr(album, fname) != new_val:
                    setattr(album, fname, new_val)
                    changed.append(fname)
            if new_cover:
                album.cover_image = new_cover
                changed.append('cover_image')
            if changed:
                album.save(update_fields=changed)
                if new_cover:
                    enqueue_model_image_variants('gallery', 'Album', album.pk)
                AuditLog.log('ALBUM_UPDATED', actor=request.user, target_model='Album', target_id=album.pk, details=f'Updated album "{album.title}"', request=request)
                messages.success(request, f'Album "{album.title}" updated.')
            else:
                messages.info(request, f'No changes made to album "{album.title}".')
            return redirect('dashboard:album_manage', album_id=album.pk)
        elif op == 'delete':
            _require_delete(request.user, 'content')
            title = album.title
            album.delete()
            AuditLog.log('ALBUM_DELETED', actor=request.user, target_model='Album', target_id=item_id, details=f'Deleted album "{title}"', request=request)
            messages.warning(request, f'Album "{title}" deleted.')
            return redirect('dashboard:gallery')

    elif item_type == 'media':
        media = get_object_or_404(MediaItem, pk=item_id)
        album_id = media.album_id
        if op == 'edit':
            _require_edit(request.user, 'content')
            media.caption = request.POST.get('caption', media.caption).strip()
            if hasattr(media, 'alt_text') and 'alt_text' in request.POST:
                media.alt_text = request.POST.get('alt_text', media.alt_text).strip()
                media.save(update_fields=['caption', 'alt_text'])
            else:
                media.save(update_fields=['caption'])
            AuditLog.log('MEDIA_ITEM_UPDATED', actor=request.user, target_model='MediaItem', target_id=media.pk, details=f'Updated photo caption/alt in album #{album_id}', request=request)
            messages.success(request, 'Photo caption & description updated.')
        elif op == 'retry':
            _require_edit(request.user, 'content')
            media.processing_status = MediaItem.PROC_PROCESSING
            media.processing_error = ''
            media.save(update_fields=['processing_status', 'processing_error'])
            enqueue_media_variants(media.pk, force=True)
            if is_ajax:
                media.refresh_from_db()
                return JsonResponse({
                    'status': 'success',
                    'message': 'Photo reprocessing queued.',
                    'processing_status': media.processing_status,
                    'processing_error': media.processing_error,
                    'thumbnail_url': media.thumbnail_url,
                })
            messages.info(request, 'Photo optimization has been re-queued.')
        elif op == 'delete':
            _require_delete(request.user, 'content')
            media.delete()
            AuditLog.log('MEDIA_ITEM_DELETED', actor=request.user, target_model='MediaItem', target_id=item_id, details=f'Deleted media item #{item_id}', request=request)
            messages.warning(request, 'Media item deleted.')
        return redirect('dashboard:album_manage', album_id=album_id)

    return redirect('dashboard:gallery')


@admin_required
def email_log_manage_view(request):
    """Delete single or selected EmailLog entries or edit/delete NewsletterSubscriber records."""
    if request.method == 'POST':
        op = request.POST.get('op') or request.POST.get('action', '')
        if op == 'edit_subscriber':
            _require_edit(request.user, 'general')
            sub_id = request.POST.get('sub_id') or request.POST.get('subscriber_id')
            sub = get_object_or_404(NewsletterSubscriber, pk=sub_id)
            old_vals = {'email': sub.email, 'name': sub.name, 'is_active': sub.is_active}
            new_email = request.POST.get('email', sub.email).strip().lower()
            if new_email and new_email != sub.email:
                if NewsletterSubscriber.objects.filter(email=new_email).exclude(pk=sub.pk).exists():
                    messages.error(request, f'Subscriber email "{new_email}" already exists.')
                    return redirect('dashboard:mailer')
                sub.email = new_email
            sub.name = request.POST.get('name', sub.name).strip()
            if 'is_active' in request.POST or '_sub_form_present' in request.POST:
                sub.is_active = request.POST.get('is_active') in ('on', 'true', '1')
            sub.save()
            AuditLog.log(
                'SUBSCRIBER_UPDATED',
                actor=request.user,
                target_model='NewsletterSubscriber',
                target_id=sub.pk,
                details=f'Updated subscriber {sub.email}',
                request=request,
                old_values=old_vals,
                new_values={'email': sub.email, 'name': sub.name, 'is_active': sub.is_active},
            )
            messages.success(request, f'Subscriber "{sub.email}" updated.')
        elif op in ('delete_log', 'delete_single'):
            _require_delete(request.user, 'general')
            log_id = request.POST.get('log_id')
            EmailLog.objects.filter(pk=log_id).delete()
            AuditLog.log('EMAIL_LOG_DELETED', actor=request.user, target_model='EmailLog', target_id=log_id, details=f'Deleted email log #{log_id}', request=request)
            messages.warning(request, 'Email delivery log entry deleted.')
        elif op in ('delete_selected_logs', 'delete_selected'):
            _require_delete(request.user, 'general')
            ids = request.POST.getlist('selected_logs') or request.POST.getlist('selected_ids')
            if ids:
                count = EmailLog.objects.filter(pk__in=ids).delete()[0]
                AuditLog.log('EMAIL_LOGS_BULK_DELETED', actor=request.user, target_model='EmailLog', details=f'Deleted {count} email log(s)', request=request)
                messages.warning(request, f'Deleted {count} email delivery log(s).')
    return redirect('dashboard:mailer')


def _apply_proposal_updates(request, prop: PartnershipProposal):
    """Apply form field updates to a PartnershipProposal and log to AuditLog."""
    old_vals = {
        'organization_name': prop.organization_name,
        'contact_person': prop.contact_person,
        'email': prop.email,
        'phone': prop.phone,
        'website': prop.website,
        'org_type': prop.org_type,
        'support_type': prop.support_type,
        'proposal_details': prop.proposal_details,
        'status': prop.status,
        'admin_notes': prop.admin_notes,
    }
    prop.organization_name = request.POST.get('organization_name', prop.organization_name).strip()
    prop.contact_person = request.POST.get('contact_person', prop.contact_person).strip()
    prop.email = request.POST.get('email', prop.email).strip()
    prop.phone = request.POST.get('phone', prop.phone).strip()
    prop.website = request.POST.get('website', prop.website).strip()
    if request.POST.get('org_type') in dict(PartnershipProposal.ORG_TYPE_CHOICES):
        prop.org_type = request.POST.get('org_type')
    raw_support = request.POST.get('support_type')
    if raw_support and raw_support.strip():
        try:
            prop.support_type = normalize_typed_value(
                TypedOption.SCOPE_PARTNERSHIP_SUPPORT,
                raw_support,
                field_label='Support / Collaboration Type',
                max_length=100,
                required=True,
            )
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return
    details_val = request.POST.get('proposal_details')
    if details_val is None:
        details_val = request.POST.get('proposal_summary')
    if details_val is not None:
        prop.proposal_details = details_val.strip()
    if 'admin_notes' in request.POST:
        prop.admin_notes = request.POST.get('admin_notes', prop.admin_notes).strip()
    if request.POST.get('status') in dict(PartnershipProposal.STATUS_CHOICES):
        prop.status = request.POST.get('status')
        prop.reviewed_at = timezone.now()
        prop.reviewed_by = request.user
    prop.save()
    new_vals = {
        'organization_name': prop.organization_name,
        'contact_person': prop.contact_person,
        'email': prop.email,
        'phone': prop.phone,
        'website': prop.website,
        'org_type': prop.org_type,
        'support_type': prop.support_type,
        'proposal_details': prop.proposal_details,
        'status': prop.status,
        'admin_notes': prop.admin_notes,
    }
    AuditLog.log(
        'PARTNERSHIP_PROPOSAL_UPDATED',
        actor=request.user,
        target_model='PartnershipProposal',
        target_id=prop.pk,
        details=f'Updated proposal {prop.reference_no} from {prop.organization_name} ({prop.get_status_display()})',
        request=request,
        old_values=old_vals,
        new_values=new_vals,
    )


@admin_required
def partnership_proposal_edit_view(request, proposal_id):
    """Edit all fields of a PartnershipProposal (status, admin notes, contact details, org type, support type, details)."""
    _require_edit(request.user, 'partnerships')
    prop = get_object_or_404(PartnershipProposal, pk=proposal_id)
    if request.method == 'POST':
        _apply_proposal_updates(request, prop)
        messages.success(request, f'Proposal {prop.reference_no} ("{prop.organization_name}") updated.')
        if request.POST.get('next') == 'detail':
            return redirect('dashboard:partnership_detail', proposal_id=prop.pk)
    return redirect('dashboard:partnerships')


@admin_required
def partnership_proposal_delete_view(request, proposal_id):
    """Soft-delete a PartnershipProposal to Trash & Archive."""
    _require_delete(request.user, 'partnerships')
    if request.method == 'POST':
        prop = get_object_or_404(PartnershipProposal, pk=proposal_id)
        prop.soft_delete(actor=request.user)
        AuditLog.log(
            'PARTNERSHIP_PROPOSAL_ARCHIVED_TO_TRASH',
            actor=request.user,
            target_model='PartnershipProposal',
            target_id=prop.pk,
            details=f'Moved proposal {prop.reference_no} ({prop.organization_name}) to Trash',
            request=request,
            old_values={'is_deleted': False, 'organization_name': prop.organization_name},
            new_values={'is_deleted': True},
        )
        messages.warning(request, f'Proposal from "{prop.organization_name}" ({prop.reference_no}) moved to Trash & Archive.')
    return redirect('dashboard:partnerships')


@admin_required
def partnership_bulk_action_view(request):
    """Bulk status change or bulk soft-delete of selected PartnershipProposal records."""
    if request.method == 'POST':
        bulk_action = request.POST.get('bulk_action') or request.POST.get('action', 'bulk_delete')
        selected_ids = request.POST.getlist('selected_proposals') or request.POST.getlist('selected_ids')
        if not selected_ids:
            messages.warning(request, 'Please select at least one partnership/equipment proposal.')
            return redirect('dashboard:partnerships')

        qs = PartnershipProposal.objects.filter(pk__in=selected_ids, is_deleted=False)
        count = qs.count()

        if bulk_action == 'bulk_delete':
            _require_delete(request.user, 'partnerships')
            orgs = list(qs.values_list('organization_name', flat=True))
            now = timezone.now()
            qs.update(is_deleted=True, deleted_at=now, deleted_by=request.user)
            AuditLog.log(
                'PARTNERSHIP_PROPOSALS_BULK_ARCHIVED_TO_TRASH',
                actor=request.user,
                target_model='PartnershipProposal',
                target_id=','.join(str(i) for i in selected_ids),
                details=f'Bulk moved {count} proposal(s) to Trash: {", ".join(orgs[:10])}',
                request=request,
                old_values={'ids': selected_ids, 'count': count},
                new_values={'is_deleted': True},
            )
            messages.warning(request, f'{count} proposal(s) moved to Trash & Archive.')
        elif bulk_action in dict(PartnershipProposal.STATUS_CHOICES):
            _require_edit(request.user, 'partnerships')
            admin_notes = request.POST.get('admin_notes', '').strip()
            update_kwargs = {
                'status': bulk_action,
                'reviewed_at': timezone.now(),
                'reviewed_by': request.user,
            }
            if admin_notes:
                update_kwargs['admin_notes'] = admin_notes
            qs.update(**update_kwargs)
            AuditLog.log(
                'PARTNERSHIP_PROPOSALS_BULK_STATUS_CHANGED',
                actor=request.user,
                target_model='PartnershipProposal',
                target_id=','.join(str(i) for i in selected_ids),
                details=f'Bulk updated {count} proposal(s) to status: {bulk_action}',
                request=request,
                new_values={'status': bulk_action, 'count': count},
            )
            messages.success(request, f'{count} proposal(s) updated to {dict(PartnershipProposal.STATUS_CHOICES).get(bulk_action, bulk_action)}.')
    return redirect('dashboard:partnerships')


@admin_required
def partner_org_edit_view(request, partner_id):
    """Edit an existing PartnerOrganization."""
    _require_edit(request.user, 'partnerships')
    org = get_object_or_404(PartnerOrganization, pk=partner_id)
    if request.method == 'POST':
        old_name = org.name
        org.name = request.POST.get('name', org.name).strip()
        raw_tier = request.POST.get('tier')
        if raw_tier is not None and raw_tier.strip():
            try:
                org.tier = normalize_typed_value(
                    TypedOption.SCOPE_PARTNER_TIER,
                    raw_tier,
                    field_label='Partner Organization Tier / Type',
                    max_length=100,
                    required=True,
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('dashboard:partnerships')
        web_val = request.POST.get('website_url') if 'website_url' in request.POST else request.POST.get('website')
        if web_val is not None:
            org.website_url = web_val.strip()
        org.description = request.POST.get('description', org.description).strip()
        try:
            if 'order' in request.POST:
                org.order = int(request.POST.get('order', org.order))
        except ValueError:
            pass
        if request.FILES.get('logo'):
            org.logo = request.FILES.get('logo')
        if 'is_active' in request.POST or '_org_form_present' in request.POST:
            org.is_active = request.POST.get('is_active') in ('on', 'true', '1')
        org.save()
        AuditLog.log(
            'PARTNER_ORG_UPDATED',
            actor=request.user,
            target_model='PartnerOrganization',
            target_id=org.pk,
            details=f'Updated partner organization "{org.name}"',
            request=request,
            old_values={'name': old_name},
            new_values={'name': org.name, 'tier': org.tier},
        )
        messages.success(request, f'Partner organization "{org.name}" updated.')
    return redirect('dashboard:partnerships')


@admin_required
def partnership_manage_view(request):
    """Unified endpoint to edit/delete PartnerOrganization or PartnershipProposal."""
    if request.method != 'POST':
        return redirect('dashboard:partnerships')

    item_type = request.POST.get('item_type', 'proposal')
    op = request.POST.get('op') or request.POST.get('action', '')
    item_id = request.POST.get('item_id') or request.POST.get('proposal_id') or request.POST.get('partner_id', '')

    if item_type == 'proposal':
        if op in ('bulk_delete', 'bulk_status'):
            return partnership_bulk_action_view(request)
        prop = get_object_or_404(PartnershipProposal, pk=item_id)
        if op == 'edit':
            _require_edit(request.user, 'partnerships')
            _apply_proposal_updates(request, prop)
            messages.success(request, f'Proposal from "{prop.organization_name}" updated.')
        elif op == 'delete':
            _require_delete(request.user, 'partnerships')
            prop.soft_delete(actor=request.user)
            AuditLog.log(
                'PARTNERSHIP_PROPOSAL_ARCHIVED_TO_TRASH',
                actor=request.user,
                target_model='PartnershipProposal',
                target_id=prop.pk,
                details=f'Moved proposal {prop.reference_no} ({prop.organization_name}) to Trash',
                request=request,
                old_values={'is_deleted': False, 'organization_name': prop.organization_name},
                new_values={'is_deleted': True},
            )
            messages.warning(request, f'Proposal from "{prop.organization_name}" moved to Trash & Archive.')
    elif item_type == 'org':
        org = get_object_or_404(PartnerOrganization, pk=item_id)
        if op == 'edit':
            return partner_org_edit_view(request, org.pk)
        elif op == 'delete':
            _require_delete(request.user, 'partnerships')
            name = org.name
            org.delete()
            AuditLog.log('PARTNER_ORG_DELETED', actor=request.user, target_model='PartnerOrganization', target_id=item_id, details=f'Deleted partner organization {name}', request=request)
            messages.warning(request, f'Partner organization "{name}" deleted.')

    return redirect('dashboard:partnerships')

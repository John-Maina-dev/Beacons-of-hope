from datetime import timedelta
from django.contrib.auth.models import Group, User
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.models import AuditLog
from .models import Profile


TYPE_GROUP_NAMES = {
    Profile.TYPE_SUPPORTER: 'User / Supporter',
    Profile.TYPE_STUDENT: 'Student / Trainee',
    Profile.TYPE_VOLUNTEER: 'Volunteer',
    Profile.TYPE_MENTOR: 'Mentor',
    Profile.TYPE_INTERN: 'Intern',
    Profile.TYPE_DONOR: 'Donor / Supporter',
    Profile.TYPE_PARTNER: 'Partner',
}

TYPE_DISPLAY_INTEREST = {
    Profile.TYPE_SUPPORTER: 'User / Supporter',
    Profile.TYPE_STUDENT: 'Trainee',
    Profile.TYPE_VOLUNTEER: 'Volunteer',
    Profile.TYPE_MENTOR: 'Mentor',
    Profile.TYPE_INTERN: 'Intern',
    Profile.TYPE_DONOR: 'Supporter',
    Profile.TYPE_PARTNER: 'Partner',
}


def normalize_user_type_code(raw: str) -> str:
    """Normalize a raw user_type or legacy interest string into a canonical Profile.TYPE_* code."""
    val = (raw or '').strip().lower()
    if not val or val in ('unassigned', 'none', 'unknown'):
        return Profile.TYPE_UNASSIGNED
    if val in ('user', 'member', 'user / supporter', 'general', 'supporter_user', 'supporter'):
        return Profile.TYPE_SUPPORTER
    if val in ('student', 'trainee', 'trainee / student', 'student / trainee', 'learner', 'cohort'):
        return Profile.TYPE_STUDENT
    if val in ('mentor', 'industry mentor', 'technical mentor'):
        return Profile.TYPE_MENTOR
    if val in ('intern', 'internship', 'university intern', 'college intern', 'attachment'):
        return Profile.TYPE_INTERN
    if val in ('volunteer', 'volunteer / mentor', 'local', 'international'):
        return Profile.TYPE_VOLUNTEER
    if val in ('donor', 'supporter / donor', 'donor / supporter', 'sponsor'):
        return Profile.TYPE_DONOR
    if val in ('partner', 'community partner / ngo', 'ngo', 'organization', 'institution', 'equipment'):
        return Profile.TYPE_PARTNER
    return Profile.TYPE_UNASSIGNED


def sync_cohort_seat_count(cohort) -> int:
    """Recalculate and persist cohort.enrolled_count from accepted non-deleted TraineeApplications."""
    if not cohort:
        return 0
    from admissions.models import TraineeApplication
    count = TraineeApplication.objects.filter(
        cohort=cohort,
        status=TraineeApplication.STATUS_ACCEPTED,
        is_deleted=False,
    ).count()
    if cohort.enrolled_count != count:
        cohort.enrolled_count = count
        cohort.save(update_fields=['enrolled_count'])
    return count


def infer_user_types(
    user: User,
    *,
    explicit_type: str | None = None,
    also_volunteer: bool | None = None,
    also_mentor: bool | None = None,
) -> tuple[str, set[str]]:
    """
    Determine a user's primary user_type and the full set of active placement types.
    Supports users who are both a Mentor and a Volunteer.
    """
    from admissions.models import TraineeApplication
    from donations.models import Donation
    from partnerships.models import PartnershipProposal
    from volunteers.models import VolunteerApplication

    profile, _ = Profile.objects.get_or_create(user=user)
    email = (user.email or '').strip()

    active_types: set[str] = set()
    primary = Profile.TYPE_UNASSIGNED

    # 1. Explicit type override (e.g. admin classification or type change)
    if explicit_type is not None:
        raw_exp = explicit_type.strip().lower()
        if raw_exp in ('both', 'volunteer_mentor', 'mentor_volunteer'):
            primary = Profile.TYPE_MENTOR
            active_types.update({Profile.TYPE_VOLUNTEER, Profile.TYPE_MENTOR})
        else:
            primary = normalize_user_type_code(explicit_type)
            if primary:
                active_types.add(primary)
    else:
        # 2. Existing profile user_type or legacy interest
        if profile.user_type:
            primary = normalize_user_type_code(profile.user_type)
            if primary:
                active_types.add(primary)
        if not primary and profile.interest:
            inferred_interest = normalize_user_type_code(profile.interest)
            if inferred_interest:
                primary = inferred_interest
                active_types.add(inferred_interest)

        if profile.is_student:
            active_types.add(Profile.TYPE_STUDENT)
        if profile.is_volunteer:
            active_types.add(Profile.TYPE_VOLUNTEER)
        if profile.is_mentor:
            active_types.add(Profile.TYPE_MENTOR)
        if getattr(profile, 'is_intern', False):
            active_types.add(Profile.TYPE_INTERN)
        if profile.is_donor:
            active_types.add(Profile.TYPE_DONOR)
        if profile.is_partner:
            active_types.add(Profile.TYPE_PARTNER)

        # 3. Check linked or matching-email applications
        q_user_or_email = Q(user=user)
        if email:
            q_user_or_email |= Q(email__iexact=email)

        if TraineeApplication.objects.filter(q_user_or_email, is_deleted=False).exists():
            active_types.add(Profile.TYPE_STUDENT)
            if not primary:
                primary = Profile.TYPE_STUDENT

        vol_apps = list(
            VolunteerApplication.objects.filter(q_user_or_email, is_deleted=False)
            .values_list('application_role', 'applicant_type')
        )
        for app_role, app_type in vol_apps:
            if app_role == VolunteerApplication.ROLE_MENTOR or app_type == VolunteerApplication.TYPE_MENTOR:
                active_types.add(Profile.TYPE_MENTOR)
                if not primary:
                    primary = Profile.TYPE_MENTOR
            elif app_role == VolunteerApplication.ROLE_INTERN or app_type == VolunteerApplication.TYPE_INTERN:
                active_types.add(Profile.TYPE_INTERN)
                active_types.add(Profile.TYPE_VOLUNTEER)
                if not primary:
                    primary = Profile.TYPE_INTERN
            else:
                active_types.add(Profile.TYPE_VOLUNTEER)
                if not primary:
                    primary = Profile.TYPE_VOLUNTEER

        if PartnershipProposal.objects.filter(q_user_or_email, is_deleted=False).exists():
            active_types.add(Profile.TYPE_PARTNER)
            if not primary:
                primary = Profile.TYPE_PARTNER

        q_don = Q(user=user)
        if email:
            q_don |= Q(donor_email__iexact=email)
        if Donation.objects.filter(q_don, is_deleted=False).exists():
            active_types.add(Profile.TYPE_DONOR)
            if not primary:
                primary = Profile.TYPE_DONOR

    # Preserve or apply explicit dual volunteer + mentor flags
    if also_volunteer is True:
        active_types.add(Profile.TYPE_VOLUNTEER)
    elif also_volunteer is False and primary != Profile.TYPE_VOLUNTEER:
        active_types.discard(Profile.TYPE_VOLUNTEER)

    if also_mentor is True:
        active_types.add(Profile.TYPE_MENTOR)
    elif also_mentor is False and primary != Profile.TYPE_MENTOR:
        active_types.discard(Profile.TYPE_MENTOR)

    # If user already has both volunteer and mentor applications (and admin didn't explicitly unset one),
    # keep both active when primary is volunteer or mentor.
    if explicit_type is not None and primary in (Profile.TYPE_VOLUNTEER, Profile.TYPE_MENTOR):
        q_ue = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        if also_volunteer is None and VolunteerApplication.objects.filter(
            q_ue, application_role=VolunteerApplication.ROLE_VOLUNTEER, is_deleted=False
        ).exists() and profile.is_volunteer and profile.is_mentor:
            active_types.add(Profile.TYPE_VOLUNTEER)
        if also_mentor is None and VolunteerApplication.objects.filter(
            q_ue, application_role=VolunteerApplication.ROLE_MENTOR, is_deleted=False
        ).exists() and profile.is_volunteer and profile.is_mentor:
            active_types.add(Profile.TYPE_MENTOR)

    if not primary and active_types:
        for pref in (
            Profile.TYPE_STUDENT,
            Profile.TYPE_MENTOR,
            Profile.TYPE_VOLUNTEER,
            Profile.TYPE_INTERN,
            Profile.TYPE_PARTNER,
            Profile.TYPE_DONOR,
            Profile.TYPE_SUPPORTER,
        ):
            if pref in active_types:
                primary = pref
                break

    return primary, active_types


@transaction.atomic
def place_user(
    user: User,
    *,
    actor: User | None = None,
    new_user_type: str | None = None,
    also_volunteer: bool | None = None,
    also_mentor: bool | None = None,
    cohort=None,
    program=None,
    send_notifications: bool = True,
    request=None,
) -> dict:
    """
    Central, idempotent placement service called whenever:
    - An admin approves or reactivates a user account
    - An admin accepts a student cohort application or approves a volunteer/mentor application
    - An admin classifies an unassigned user or changes a user's type
    - The backfill management command runs (--apply)
    """
    from admissions.models import Cohort, TraineeApplication
    from donations.models import Donation
    from partnerships.models import PartnershipProposal
    from programs.models import Program
    from volunteers.models import VolunteerApplication

    profile, _ = Profile.objects.select_for_update().get_or_create(user=user)
    old_type = profile.user_type or ''
    old_active_types = {
        t for t, flag in (
            (Profile.TYPE_STUDENT, profile.is_student),
            (Profile.TYPE_VOLUNTEER, profile.is_volunteer),
            (Profile.TYPE_MENTOR, profile.is_mentor),
            (Profile.TYPE_INTERN, getattr(profile, 'is_intern', False)),
            (Profile.TYPE_DONOR, profile.is_donor),
            (Profile.TYPE_PARTNER, profile.is_partner),
        ) if flag
    }

    primary_type, active_types = infer_user_types(
        user,
        explicit_type=new_user_type,
        also_volunteer=also_volunteer,
        also_mentor=also_mentor,
    )

    is_approved_user = (
        profile.status == Profile.STATUS_APPROVED
        or user.is_superuser
        or user.is_staff
    )
    now = timezone.now()
    full_name = (user.get_full_name() or user.username).strip()
    email = (user.email or '').strip()
    phone = (profile.phone or '').strip() or '+254700000000'

    # 1. Sync Django Groups (both role group and placement type groups)
    profile.sync_role_and_groups(save_user=True)
    all_type_groups = list(Group.objects.filter(name__in=TYPE_GROUP_NAMES.values()))
    if all_type_groups:
        user.groups.remove(*all_type_groups)
    for t_code in active_types:
        g_name = TYPE_GROUP_NAMES.get(t_code)
        if g_name:
            grp, _ = Group.objects.get_or_create(name=g_name)
            user.groups.add(grp)

    # 2. If admin changed user_type away from a previous type, archive old list placement without deleting data
    removed_types = old_active_types - active_types
    if new_user_type is not None and old_type and old_type not in active_types:
        removed_types.add(old_type)

    affected_cohorts = set()
    if Profile.TYPE_STUDENT in removed_types:
        q_st = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        for st_app in TraineeApplication.objects.filter(q_st, is_deleted=False):
            if st_app.cohort_id:
                affected_cohorts.add(st_app.cohort)
            st_app.soft_delete(actor=actor)

    if Profile.TYPE_VOLUNTEER in removed_types:
        q_vol = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        for v_app in VolunteerApplication.objects.filter(
            q_vol, application_role=VolunteerApplication.ROLE_VOLUNTEER, is_deleted=False
        ):
            v_app.soft_delete(actor=actor)

    if Profile.TYPE_MENTOR in removed_types:
        q_mnt = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        for m_app in VolunteerApplication.objects.filter(
            q_mnt, application_role=VolunteerApplication.ROLE_MENTOR, is_deleted=False
        ):
            m_app.soft_delete(actor=actor)

    for c_obj in affected_cohorts:
        sync_cohort_seat_count(c_obj)

    created_records = []
    linked_records = []

    # 3. Place into Student / Trainee list (TraineeApplication + Cohort seat count)
    if Profile.TYPE_STUDENT in active_types and not profile.is_deleted:
        q_st = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        st_app = (
            TraineeApplication.objects.filter(q_st, is_deleted=False).order_by('-applied_at').first()
            or TraineeApplication.objects.filter(q_st, is_deleted=True).order_by('-applied_at').first()
        )
        target_prog = program or (cohort.program if cohort else None)
        if not target_prog and st_app:
            target_prog = st_app.program
        if not target_prog:
            target_prog = Program.objects.filter(is_active=True).order_by('order', 'id').first() or Program.objects.first()

        target_cohort = cohort or (st_app.cohort if st_app else None)
        if not target_cohort and target_prog:
            target_cohort = (
                Cohort.objects.filter(program=target_prog, is_active=True, status=Cohort.STATUS_OPEN)
                .order_by('-start_date')
                .first()
                or Cohort.objects.filter(is_active=True, status=Cohort.STATUS_OPEN).order_by('-start_date').first()
            )

        if st_app:
            update_f = []
            if st_app.is_deleted:
                st_app.is_deleted = False
                st_app.deleted_at = None
                st_app.deleted_by = None
                update_f.extend(['is_deleted', 'deleted_at', 'deleted_by'])
            if st_app.user_id != user.id:
                st_app.user = user
                update_f.append('user')
            if email and not st_app.email:
                st_app.email = email
                update_f.append('email')
            if cohort and st_app.cohort_id != cohort.id:
                if st_app.cohort:
                    affected_cohorts.add(st_app.cohort)
                st_app.cohort = cohort
                st_app.program = cohort.program
                update_f.extend(['cohort', 'program'])
            elif not st_app.cohort_id and target_cohort:
                st_app.cohort = target_cohort
                update_f.append('cohort')
            if program and st_app.program_id != program.id and not cohort:
                st_app.program = program
                update_f.append('program')
            if is_approved_user and st_app.status != TraineeApplication.STATUS_ACCEPTED:
                st_app.status = TraineeApplication.STATUS_ACCEPTED
                st_app.reviewed_at = st_app.reviewed_at or now
                st_app.reviewed_by = st_app.reviewed_by or actor
                update_f.extend(['status', 'reviewed_at', 'reviewed_by'])
            if update_f:
                st_app.save(update_fields=list(dict.fromkeys(update_f)))
            if st_app.cohort:
                sync_cohort_seat_count(st_app.cohort)
            for c_old in affected_cohorts:
                sync_cohort_seat_count(c_old)
            linked_records.append(f'TraineeApplication:{st_app.reference_no}')
        elif target_prog:
            st_app = TraineeApplication.objects.create(
                user=user,
                full_name=full_name,
                email=email,
                phone_whatsapp=phone[:25],
                age=21,
                gender=TraineeApplication.GENDER_OTHER,
                sub_county_ward='Kisii County',
                guardian_name_contact='On file (Member Portal)',
                program=target_prog,
                cohort=target_cohort,
                education_background='Registered via Member Portal',
                motivation_statement='Enrolled community member placed via smart account approval.',
                status=(TraineeApplication.STATUS_ACCEPTED if is_approved_user else TraineeApplication.STATUS_PENDING),
                reviewed_at=(now if is_approved_user else None),
                reviewed_by=(actor if is_approved_user else None),
            )
            if st_app.cohort:
                sync_cohort_seat_count(st_app.cohort)
            created_records.append(f'TraineeApplication:{st_app.reference_no}')

    # 4. Place into Volunteer list (VolunteerApplication with application_role='volunteer')
    if Profile.TYPE_VOLUNTEER in active_types and not profile.is_deleted:
        q_vol = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        v_app = (
            VolunteerApplication.objects.filter(
                q_vol, application_role=VolunteerApplication.ROLE_VOLUNTEER, is_deleted=False
            ).order_by('-created_at').first()
            or VolunteerApplication.objects.filter(
                q_vol, application_role=VolunteerApplication.ROLE_VOLUNTEER, is_deleted=True
            ).order_by('-created_at').first()
        )
        if v_app:
            update_f = []
            if v_app.is_deleted:
                v_app.is_deleted = False
                v_app.deleted_at = None
                v_app.deleted_by = None
                update_f.extend(['is_deleted', 'deleted_at', 'deleted_by'])
            if v_app.user_id != user.id:
                v_app.user = user
                update_f.append('user')
            if is_approved_user and v_app.status != VolunteerApplication.STATUS_APPROVED:
                v_app.status = VolunteerApplication.STATUS_APPROVED
                v_app.reviewed_at = v_app.reviewed_at or now
                v_app.reviewed_by = v_app.reviewed_by or actor
                update_f.extend(['status', 'reviewed_at', 'reviewed_by'])
            if update_f:
                v_app.save(update_fields=list(dict.fromkeys(update_f)))
            linked_records.append(f'VolunteerApplication:{v_app.reference_no}')
        else:
            today = timezone.localdate()
            v_app = VolunteerApplication.objects.create(
                user=user,
                application_role=VolunteerApplication.ROLE_VOLUNTEER,
                full_name=full_name,
                email=email or f'{user.username}@beaconsofhope.local',
                phone=phone[:30],
                country_of_origin='Kenya',
                applicant_type=VolunteerApplication.TYPE_LOCAL,
                area_of_interest='Community Welfare & Youth Empowerment',
                skills_summary='Registered volunteer placed via smart account approval.',
                available_start_date=today,
                available_end_date=today + timedelta(days=90),
                status=(VolunteerApplication.STATUS_APPROVED if is_approved_user else VolunteerApplication.STATUS_PENDING),
                reviewed_at=(now if is_approved_user else None),
                reviewed_by=(actor if is_approved_user else None),
                invitation_email_status='accepted',
            )
            created_records.append(f'VolunteerApplication:{v_app.reference_no}')

    # 5. Place into Mentor list (VolunteerApplication with application_role='mentor')
    if Profile.TYPE_MENTOR in active_types and not profile.is_deleted:
        q_mnt = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        m_app = (
            VolunteerApplication.objects.filter(
                q_mnt, application_role=VolunteerApplication.ROLE_MENTOR, is_deleted=False
            ).order_by('-created_at').first()
            or VolunteerApplication.objects.filter(
                q_mnt, application_role=VolunteerApplication.ROLE_MENTOR, is_deleted=True
            ).order_by('-created_at').first()
        )
        if m_app:
            update_f = []
            if m_app.is_deleted:
                m_app.is_deleted = False
                m_app.deleted_at = None
                m_app.deleted_by = None
                update_f.extend(['is_deleted', 'deleted_at', 'deleted_by'])
            if m_app.user_id != user.id:
                m_app.user = user
                update_f.append('user')
            if is_approved_user and m_app.status != VolunteerApplication.STATUS_APPROVED:
                m_app.status = VolunteerApplication.STATUS_APPROVED
                m_app.reviewed_at = m_app.reviewed_at or now
                m_app.reviewed_by = m_app.reviewed_by or actor
                update_f.extend(['status', 'reviewed_at', 'reviewed_by'])
            if update_f:
                m_app.save(update_fields=list(dict.fromkeys(update_f)))
            linked_records.append(f'MentorApplication:{m_app.reference_no}')
        else:
            today = timezone.localdate()
            m_app = VolunteerApplication.objects.create(
                user=user,
                application_role=VolunteerApplication.ROLE_MENTOR,
                full_name=full_name,
                email=email or f'{user.username}@beaconsofhope.local',
                phone=phone[:30],
                country_of_origin='Kenya',
                applicant_type=VolunteerApplication.TYPE_MENTOR,
                area_of_interest='ICT, Coding & Technical Mentorship',
                skills_summary='Registered mentor placed via smart account approval.',
                available_start_date=today,
                available_end_date=today + timedelta(days=180),
                status=(VolunteerApplication.STATUS_APPROVED if is_approved_user else VolunteerApplication.STATUS_PENDING),
                reviewed_at=(now if is_approved_user else None),
                reviewed_by=(actor if is_approved_user else None),
                invitation_email_status='accepted',
            )
            created_records.append(f'MentorApplication:{m_app.reference_no}')

    # 5b. Place into Intern list (VolunteerApplication with application_role='intern')
    if Profile.TYPE_INTERN in active_types and not profile.is_deleted:
        q_int = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        i_app = (
            VolunteerApplication.objects.filter(
                q_int,
                Q(application_role=VolunteerApplication.ROLE_INTERN) | Q(applicant_type=VolunteerApplication.TYPE_INTERN),
                is_deleted=False,
            ).order_by('-created_at').first()
            or VolunteerApplication.objects.filter(
                q_int,
                Q(application_role=VolunteerApplication.ROLE_INTERN) | Q(applicant_type=VolunteerApplication.TYPE_INTERN),
                is_deleted=True,
            ).order_by('-created_at').first()
        )
        if i_app:
            update_f = []
            if i_app.is_deleted:
                i_app.is_deleted = False
                i_app.deleted_at = None
                i_app.deleted_by = None
                update_f.extend(['is_deleted', 'deleted_at', 'deleted_by'])
            if i_app.user_id != user.id:
                i_app.user = user
                update_f.append('user')
            if i_app.application_role != VolunteerApplication.ROLE_INTERN:
                i_app.application_role = VolunteerApplication.ROLE_INTERN
                update_f.append('application_role')
            if is_approved_user and i_app.status != VolunteerApplication.STATUS_APPROVED:
                i_app.status = VolunteerApplication.STATUS_APPROVED
                i_app.reviewed_at = i_app.reviewed_at or now
                i_app.reviewed_by = i_app.reviewed_by or actor
                update_f.extend(['status', 'reviewed_at', 'reviewed_by'])
            if update_f:
                i_app.save(update_fields=list(dict.fromkeys(update_f)))
            linked_records.append(f'InternApplication:{i_app.reference_no}')
        else:
            today = timezone.localdate()
            i_app = VolunteerApplication.objects.create(
                user=user,
                application_role=VolunteerApplication.ROLE_INTERN,
                full_name=full_name,
                email=email or f'{user.username}@beaconsofhope.local',
                phone=phone[:30],
                country_of_origin='Kenya',
                applicant_type=VolunteerApplication.TYPE_INTERN,
                area_of_interest='ICT, Coding & Technical Mentorship',
                skills_summary='Registered intern placed via smart account approval.',
                available_start_date=today,
                available_end_date=today + timedelta(days=90),
                status=(VolunteerApplication.STATUS_APPROVED if is_approved_user else VolunteerApplication.STATUS_PENDING),
                reviewed_at=(now if is_approved_user else None),
                reviewed_by=(actor if is_approved_user else None),
                invitation_email_status='accepted',
            )
            created_records.append(f'InternApplication:{i_app.reference_no}')

    # 6. Link Donor / Partner records if applicable
    if Profile.TYPE_DONOR in active_types and email:
        linked_dons = Donation.objects.filter(donor_email__iexact=email, user__isnull=True).update(user=user)
        if linked_dons:
            linked_records.append(f'Donations:{linked_dons}')

    if Profile.TYPE_PARTNER in active_types and not profile.is_deleted:
        q_prt = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        p_prop = PartnershipProposal.objects.filter(q_prt, is_deleted=False).order_by('-submitted_at').first()
        if p_prop:
            update_f = []
            if p_prop.user_id != user.id:
                p_prop.user = user
                update_f.append('user')
            if is_approved_user and p_prop.status in (PartnershipProposal.STATUS_NEW, PartnershipProposal.STATUS_REVIEW):
                p_prop.status = PartnershipProposal.STATUS_ONBOARDED
                p_prop.reviewed_at = p_prop.reviewed_at or now
                p_prop.reviewed_by = p_prop.reviewed_by or actor
                update_f.extend(['status', 'reviewed_at', 'reviewed_by'])
            if update_f:
                p_prop.save(update_fields=list(dict.fromkeys(update_f)))
            linked_records.append(f'PartnershipProposal:{p_prop.reference_no}')
        else:
            p_prop = PartnershipProposal.objects.create(
                user=user,
                proposal_category=PartnershipProposal.CATEGORY_PARTNER,
                organization_name=f'{full_name} Organization',
                contact_person=full_name,
                email=email or f'{user.username}@beaconsofhope.local',
                phone=phone[:30],
                org_type=PartnershipProposal.ORG_NGO,
                support_type='Strategic Curriculum & Research Collaboration',
                proposal_details='Registered community partner placed via smart account approval.',
                status=(PartnershipProposal.STATUS_ONBOARDED if is_approved_user else PartnershipProposal.STATUS_NEW),
                reviewed_at=(now if is_approved_user else None),
                reviewed_by=(actor if is_approved_user else None),
                invitation_email_status='accepted',
            )
            created_records.append(f'PartnershipProposal:{p_prop.reference_no}')

    # 7. Persist Profile flags & placement history
    history = list(profile.placement_history or [])
    type_changed = (old_type != primary_type) or (old_active_types != active_types)
    if type_changed:
        history.append({
            'from_type': old_type or 'unassigned',
            'to_type': primary_type or 'unassigned',
            'active_types': sorted(active_types),
            'actor': actor.username if actor else 'system',
            'timestamp': now.isoformat(),
        })

    profile.user_type = primary_type
    profile.is_student = Profile.TYPE_STUDENT in active_types
    profile.is_volunteer = (Profile.TYPE_VOLUNTEER in active_types) or (Profile.TYPE_INTERN in active_types)
    profile.is_mentor = Profile.TYPE_MENTOR in active_types
    profile.is_intern = Profile.TYPE_INTERN in active_types
    profile.is_donor = Profile.TYPE_DONOR in active_types
    profile.is_partner = Profile.TYPE_PARTNER in active_types
    if primary_type and TYPE_DISPLAY_INTEREST.get(primary_type):
        profile.interest = TYPE_DISPLAY_INTEREST[primary_type]
    profile.placement_history = history
    if is_approved_user and active_types and not profile.placed_at:
        profile.placed_at = now

    profile.save(
        update_fields=[
            'user_type',
            'is_student',
            'is_volunteer',
            'is_mentor',
            'is_intern',
            'is_donor',
            'is_partner',
            'interest',
            'placement_history',
            'placed_at',
            'updated_at',
        ]
    )

    action_code = 'USER_TYPE_CHANGED' if (new_user_type is not None and old_type and old_type != primary_type) else 'USER_PLACED'
    AuditLog.log(
        action_code,
        actor=actor,
        target_model='User',
        target_id=user.pk,
        details=(
            f'Placed @{user.username} as {profile.placement_badge_label} '
            f'(active={sorted(active_types)}, created={created_records}, linked={linked_records})'
        ),
        old_values={'user_type': old_type, 'active_types': sorted(old_active_types)},
        new_values={'user_type': primary_type, 'active_types': sorted(active_types)},
        request=request,
    )

    # 8. Send welcome notification & email if requested
    if send_notifications and is_approved_user:
        role_label = profile.placement_badge_label
        try:
            from notifications.models import Notification
            Notification.create_for_user(
                user=user,
                title=f'Account Approved — Welcome ({role_label})!',
                message=(
                    f'Your account has been verified and placed in the {role_label} portal. '
                    'Welcome to Beacons of Hope!'
                ),
                link_url='/accounts/portal/',
                notification_type=Notification.TYPE_SUCCESS,
            )
        except Exception:
            pass

        if email:
            try:
                from mailer.services import send_templated_email
                send_templated_email(
                    template_key='approved',
                    recipient=email,
                    context={
                        'name': user.first_name or user.username,
                        'role': role_label,
                        'portal_url': '/accounts/portal/',
                    },
                    async_send=True,
                )
            except Exception:
                pass

    return {
        'user_id': user.id,
        'username': user.username,
        'old_type': old_type,
        'primary_type': primary_type,
        'active_types': sorted(active_types),
        'created_records': created_records,
        'linked_records': linked_records,
    }


@transaction.atomic
def handle_user_deactivation(user: User, *, new_status: str, reason: str = '', actor: User | None = None, request=None):
    """
    Remove rejected or suspended users from active placement lists while keeping all records & history.
    """
    from admissions.models import TraineeApplication
    from volunteers.models import VolunteerApplication

    profile, _ = Profile.objects.select_for_update().get_or_create(user=user)
    email = (user.email or '').strip()
    now = timezone.now()

    q_ue = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
    affected_cohorts = set()

    for st_app in TraineeApplication.objects.filter(q_ue, is_deleted=False):
        if st_app.cohort:
            affected_cohorts.add(st_app.cohort)
        st_app.soft_delete(actor=actor)

    for v_app in VolunteerApplication.objects.filter(q_ue, is_deleted=False):
        v_app.soft_delete(actor=actor)

    for c_obj in affected_cohorts:
        sync_cohort_seat_count(c_obj)

    history = list(profile.placement_history or [])
    history.append({
        'event': f'deactivated_{new_status}',
        'reason': reason,
        'previous_type': profile.user_type or 'unassigned',
        'actor': actor.username if actor else 'system',
        'timestamp': now.isoformat(),
    })
    profile.placement_history = history
    profile.save(update_fields=['placement_history', 'updated_at'])

    AuditLog.log(
        f'USER_PLACEMENT_DEACTIVATED_{new_status.upper()}',
        actor=actor,
        target_model='User',
        target_id=user.pk,
        details=f'Removed @{user.username} from active lists due to status={new_status} ({reason})',
        request=request,
    )


@transaction.atomic
def change_user_roles(
    target_user: User,
    *,
    actor: User,
    new_role: str | None = None,
    community_roles: list[str] | None = None,
    confirm_superadmin: str = '',
    request=None,
    send_notifications: bool = True,
) -> dict:
    """
    Atomic single/multi-role update service (Part 3):
    - Server-side enforces `user_can_manage_roles(actor)` (Super Admin or explicitly permitted Admin)
    - Never lets a non-superuser Admin edit/demote a Super Admin or promote anyone to Super Admin
    - Protects the last active Super Admin and self-demotion from Super Admin
    - Requires typed confirmation word ('CONFIRM' or 'SUPERADMIN') when granting/revoking Super Admin
    - Syncs Django Groups/staff/superuser flags, runs `place_user()` so list placements update atomically,
      records role-change history + AuditLog, sends in-app Notification, and emails via `role_changed` template.
    """
    from django.core.exceptions import PermissionDenied, ValidationError
    from .models import is_last_superuser, is_superuser_or_superadmin, user_can_manage_roles

    if not user_can_manage_roles(actor):
        raise PermissionDenied('You do not have permission to change user roles.')

    profile, _ = Profile.objects.select_for_update().get_or_create(user=target_user)
    old_system_role = profile.role
    old_user_type = profile.user_type or Profile.TYPE_SUPPORTER
    old_badge = f"{profile.get_role_display()} ({profile.placement_badge_label})"

    actor_is_super = is_superuser_or_superadmin(actor)
    target_is_super = is_superuser_or_superadmin(target_user)

    if target_is_super and not actor_is_super:
        raise PermissionDenied('Only a Super Admin can modify or change the role of a Super Admin.')

    # Interpret unified `new_role`: can be a system role ('user', 'admin', 'super_admin') OR
    # a direct community role option ('volunteer', 'mentor', 'student', 'intern', 'supporter', 'partner', 'donor', 'member').
    raw_items = [r.strip() for r in (community_roles or []) if r and r.strip()]
    requested_list = [r.lower() for r in raw_items]
    if new_role:
        raw = new_role.strip().lower()
    elif requested_list:
        raw = requested_list[0]
    else:
        raw = old_system_role

    valid_system_roles = {Profile.ROLE_USER, Profile.ROLE_ADMIN, Profile.ROLE_SUPER_ADMIN}
    valid_community_map = {
        'member': Profile.TYPE_SUPPORTER,
        'supporter': Profile.TYPE_SUPPORTER,
        'user_supporter': Profile.TYPE_SUPPORTER,
        'student': Profile.TYPE_STUDENT,
        'trainee': Profile.TYPE_STUDENT,
        'volunteer': Profile.TYPE_VOLUNTEER,
        'mentor': Profile.TYPE_MENTOR,
        'intern': Profile.TYPE_INTERN,
        'donor': Profile.TYPE_DONOR,
        'partner': Profile.TYPE_PARTNER,
    }
    custom_group_lookup = {
        g.name.lower(): g
        for g in Group.objects.exclude(name__in=('SuperAdmin', 'Admin', 'User'))
    }

    target_system_role = old_system_role
    selected_community_types: list[str] = []

    if raw in valid_system_roles:
        target_system_role = raw
    elif raw in valid_community_map:
        target_system_role = Profile.ROLE_USER if old_system_role == Profile.ROLE_SUPER_ADMIN else old_system_role
        if old_system_role == Profile.ROLE_ADMIN:
            target_system_role = Profile.ROLE_USER
        selected_community_types.append(valid_community_map[raw])
    elif raw in custom_group_lookup:
        target_system_role = old_system_role
    else:
        # Unknown/tampered role value
        raise ValidationError(f'Invalid role selection: "{new_role}".')

    for cr in requested_list:
        if cr in valid_system_roles:
            if cr == Profile.ROLE_SUPER_ADMIN or target_system_role != Profile.ROLE_SUPER_ADMIN:
                target_system_role = cr
        elif cr in valid_community_map:
            mapped = valid_community_map[cr]
            if mapped not in selected_community_types:
                selected_community_types.append(mapped)

    # Security checks on system role escalation/demotion
    if target_system_role == Profile.ROLE_SUPER_ADMIN and not actor_is_super:
        raise PermissionDenied('Only a Super Admin can grant Super Admin privileges.')

    superadmin_status_changing = (old_system_role == Profile.ROLE_SUPER_ADMIN) != (
        target_system_role == Profile.ROLE_SUPER_ADMIN
    )
    if superadmin_status_changing:
        if old_system_role == Profile.ROLE_SUPER_ADMIN:
            if target_user.pk == actor.pk:
                raise ValidationError('You cannot demote your own Super Admin account.')
            if is_last_superuser(target_user):
                raise ValidationError('Cannot demote the last Super Admin account in the system.')
        if (confirm_superadmin or '').strip().upper() not in ('CONFIRM', 'SUPERADMIN'):
            raise ValidationError(
                'Changing Super Admin status requires typing CONFIRM in the confirmation box.'
            )

    # Persist system role change & Django auth flags/groups
    now = timezone.now()
    profile.role = target_system_role
    if profile.status == Profile.STATUS_PENDING and target_system_role in (Profile.ROLE_ADMIN, Profile.ROLE_SUPER_ADMIN):
        profile.status = Profile.STATUS_APPROVED
        profile.approved_by = actor
        profile.approved_at = now
        profile.email_verified = True
        profile.email_verified_at = now
    profile.save()
    profile.sync_role_and_groups(save_user=True)

    # Sync custom/non-system Django Groups passed by name if any (only existing valid Groups)
    if community_roles is not None:
        non_system_existing = target_user.groups.exclude(name__in=('SuperAdmin', 'Admin', 'User'))
        target_user.groups.remove(*non_system_existing)
    for cr in requested_list:
        grp = custom_group_lookup.get(cr)
        if grp:
            target_user.groups.add(grp)

    # Sync placement lists if community types were chosen (or keep/place current community type)
    if selected_community_types:
        primary_comm = selected_community_types[0]
        also_vol = Profile.TYPE_VOLUNTEER in selected_community_types
        also_mnt = Profile.TYPE_MENTOR in selected_community_types
        place_user(
            target_user,
            actor=actor,
            new_user_type=primary_comm,
            also_volunteer=also_vol,
            also_mentor=also_mnt,
            send_notifications=False,
            request=request,
        )
    elif profile.is_approved:
        place_user(
            target_user,
            actor=actor,
            send_notifications=False,
            request=request,
        )

    profile.refresh_from_db()
    new_badge = f"{profile.get_role_display()} ({profile.placement_badge_label})"

    history = list(profile.placement_history or [])
    history.append({
        'event': 'role_changed',
        'from_role': old_system_role,
        'to_role': target_system_role,
        'from_type': old_user_type,
        'to_type': profile.user_type,
        'community_roles': selected_community_types,
        'actor': actor.username if actor else 'system',
        'timestamp': now.isoformat(),
    })
    profile.placement_history = history[-40:]
    profile.save(update_fields=['placement_history', 'updated_at'])

    AuditLog.log(
        'USER_ROLE_CHANGED',
        actor=actor,
        target_model='User',
        target_id=target_user.pk,
        details=f'Role changed for @{target_user.username}: {old_badge} -> {new_badge}',
        request=request,
        old_values={'role': old_system_role, 'user_type': old_user_type},
        new_values={'role': target_system_role, 'user_type': profile.user_type, 'community_roles': selected_community_types},
    )

    email_warning = ''
    if send_notifications:
        try:
            from notifications.models import Notification
            Notification.create_for_user(
                user=target_user,
                title=f'Your Role Has Been Updated to {new_badge}',
                message=(
                    f'An administrator ({actor.username}) updated your system role and placement from '
                    f'{old_badge} to {new_badge}.'
                ),
                link_url='/accounts/portal/',
                notification_type=Notification.TYPE_INFO,
            )
        except Exception:
            pass

        if target_user.email:
            try:
                from django.conf import settings
                from mailer.models import EmailConfiguration
                from mailer.services import send_templated_email
                cfg = EmailConfiguration.get_solo()
                is_locmem = 'locmem' in getattr(settings, 'EMAIL_BACKEND', '').lower()
                if not is_locmem and (not cfg.host or not cfg.from_email):
                    email_warning = 'Role updated, but SMTP email is not configured — user was notified in-app only.'
                else:
                    ok = send_templated_email(
                        template_key='role_changed',
                        recipient=target_user.email,
                        context={
                            'name': target_user.get_full_name() or target_user.username,
                            'role': new_badge,
                            'old_role': old_badge,
                            'portal_url': '/accounts/portal/',
                        },
                        sender_user=actor,
                        async_send=True,
                    )
                    if not ok:
                        email_warning = f'Role updated, but role-change email could not be queued to {target_user.email}.'
            except Exception as exc:
                email_warning = f'Role updated, but email notification failed: {exc}'

    return {
        'user_id': target_user.id,
        'username': target_user.username,
        'old_role': old_system_role,
        'new_role': target_system_role,
        'old_badge': old_badge,
        'new_badge': new_badge,
        'email_warning': email_warning,
    }



# ==============================================================================
# CENTRAL APPLICATION INTAKE, ROUTING, LIFECYCLE & RECLASSIFICATION ENGINE
# ==============================================================================

def _normalize_phone_tail(phone: str) -> str:
    """Return last 9 digits of a phone number for secondary person matching."""
    import re
    digits = re.sub(r'\D+', '', phone or '')
    return digits[-9:] if len(digits) >= 9 else digits


def match_or_link_person(email: str = '', phone: str = '', request_user=None) -> User | None:
    """
    Find an existing User account by:
    1. Authenticated request_user (if email is blank or matches request_user.email)
    2. Verified email (case-insensitive)
    3. Phone number tail (last 9 digits) on Profile when email is blank or matches
    Never duplicates accounts and allows one person to hold multiple roles.
    """
    clean_email = (email or '').strip().lower()
    if request_user and getattr(request_user, 'is_authenticated', False):
        if not clean_email or (request_user.email or '').strip().lower() == clean_email:
            return request_user

    if clean_email:
        matched = User.objects.filter(email__iexact=clean_email).order_by('id').first()
        if matched:
            return matched

    phone_tail = _normalize_phone_tail(phone)
    if phone_tail and len(phone_tail) == 9:
        prof = Profile.objects.select_related('user').filter(phone__endswith=phone_tail).order_by('id').first()
        if prof and prof.user:
            # Only link by phone if the application has no email or the existing user has no conflicting email
            user_email = (prof.user.email or '').strip().lower()
            if not clean_email or not user_email or user_email == clean_email:
                return prof.user

    return None


def find_application_by_invite_token(token: str):
    """
    Look up an application across VolunteerApplication, TraineeApplication, and PartnershipProposal
    by its single-use invitation_token.
    """
    if not token:
        return None
    from admissions.models import TraineeApplication
    from partnerships.models import PartnershipProposal
    from volunteers.models import VolunteerApplication

    app = (
        VolunteerApplication.objects.select_related('opportunity', 'user')
        .filter(invitation_token=token, is_deleted=False)
        .first()
    )
    if app:
        return app

    st_app = (
        TraineeApplication.objects.select_related('program', 'cohort', 'user')
        .filter(invitation_token=token, is_deleted=False)
        .first()
    )
    if st_app:
        return st_app

    prop = (
        PartnershipProposal.objects.select_related('user', 'partner_organization')
        .filter(invitation_token=token, is_deleted=False)
        .first()
    )
    return prop


def dispatch_application_invitation_or_confirm(
    record,
    *,
    config=None,
    request=None,
    async_send: bool = True,
    force_new_token: bool = False,
    sender_user=None,
) -> bool:
    """
    Unified post-submission applicant email dispatcher for all 8 application types:
    - For applicants with an existing User account: links the record to that User and sends
      `application_linked_existing_account` with a sign-in button.
    - For applicants without a User account (when config.send_account_invite is True and record supports
      invitation tokens): issues a single-use expiring token (/accounts/invite/<token>/) and sends the
      configured confirmation + invitation template in the background with retries.
    - For General Enquiries (or types with send_account_invite=False): sends the confirmation template
      with reference number.
    - Records delivery status on `record.invitation_email_status` and `EmailLog` so failures never block
      submission and are visible in the dashboard with a 1-click Resend button.
    """
    from django.conf import settings
    from django.urls import reverse
    from core.models import ApplicationTypeConfig
    from mailer.models import EmailConfiguration, EmailLog, EmailTemplate
    from mailer.services import _deliver_email_worker, _email_executor, render_branded_email, send_templated_email

    email = (getattr(record, 'email', '') or '').strip()
    if not email:
        return False

    type_key = getattr(record, 'application_type_key', 'volunteer')
    if not config:
        config = ApplicationTypeConfig.get_for_type(type_key)

    base_url = getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000').rstrip('/')
    existing_user = getattr(record, 'user', None) or User.objects.filter(email__iexact=email).first()

    # Extract display fields across TraineeApplication, VolunteerApplication, PartnershipProposal, ContactMessage
    applicant_name = (
        getattr(record, 'full_name', None)
        or getattr(record, 'contact_person', None)
        or getattr(record, 'name', None)
        or 'Applicant'
    )
    organization_name = getattr(record, 'organization_name', '') or applicant_name
    phone_val = getattr(record, 'phone', None) or getattr(record, 'phone_whatsapp', '') or ''
    role_label = config.label if config else type_key.title()

    if type_key == 'student':
        prog_title = record.program.title if getattr(record, 'program', None) else 'Training Pathway'
        cohort_title = record.cohort.name if getattr(record, 'cohort', None) else 'Upcoming Intake'
        role_context = f'{prog_title} ({cohort_title})'
        availability_str = cohort_title
        skills_str = (getattr(record, 'motivation_statement', '') or '')[:240]
    elif type_key in ('volunteer', 'mentor', 'intern'):
        prog_title = (
            record.opportunity.title
            if getattr(record, 'opportunity', None)
            else record.get_area_of_interest_display()
        )
        cohort_title = prog_title
        role_context = prog_title
        start_d = getattr(record, 'available_start_date', None)
        end_d = getattr(record, 'available_end_date', None)
        availability_str = f'{start_d:%b %d, %Y} to {end_d:%b %d, %Y}' if (start_d and end_d) else 'Flexible'
        skills_str = (getattr(record, 'skills_summary', '') or '')[:240]
    elif type_key in ('partner', 'equipment', 'sponsor'):
        prog_title = record.get_support_type_display() if hasattr(record, 'get_support_type_display') else getattr(record, 'support_type', '')
        cohort_title = organization_name
        role_context = f'{organization_name} — {prog_title}'
        availability_str = 'Immediate'
        skills_str = (getattr(record, 'proposal_details', '') or '')[:240]
    else:
        prog_title = getattr(record, 'subject', 'General Community Enquiry')
        cohort_title = ''
        role_context = prog_title
        availability_str = ''
        skills_str = (getattr(record, 'message', '') or '')[:240]

    has_invite_support = hasattr(record, 'issue_invitation_token')
    should_invite = bool(has_invite_support and (not config or config.send_account_invite))

    if existing_user and not force_new_token and has_invite_support:
        update_f = []
        if record.user_id != existing_user.id:
            record.user = existing_user
            update_f.append('user')
        if record.invitation_email_status != 'existing_user':
            record.invitation_email_status = 'existing_user'
            update_f.append('invitation_email_status')
        if update_f:
            record.save(update_fields=update_f)

        login_path = reverse('accounts:login')
        login_url = request.build_absolute_uri(login_path) if request else f'{base_url}{login_path}'
        return send_templated_email(
            template_key='application_linked_existing_account',
            recipient=email,
            context={
                'name': applicant_name,
                'reference_no': record.reference_no,
                'application_role': role_label,
                'role': role_context,
                'login_url': login_url,
            },
            sender_user=sender_user,
            async_send=async_send,
        )

    invite_url = f'{base_url}{reverse("accounts:login")}'
    if should_invite:
        expiry_days = config.invitation_expiry_days if config else 7
        token = record.issue_invitation_token(expiry_days=expiry_days)
        invite_path = reverse('accounts:volunteer_invite_signup', kwargs={'token': token})
        invite_url = request.build_absolute_uri(invite_path) if request else f'{base_url}{invite_path}'

    template_key = (config.tpl_submission_confirm if config else '') or 'volunteer_application_invite'
    EmailTemplate.seed_default_templates()
    template = EmailTemplate.objects.filter(template_key=template_key).first()
    if not template:
        if has_invite_support:
            record.invitation_email_status = 'failed'
            record.invitation_last_error = f'Missing EmailTemplate {template_key}'
            record.save(update_fields=['invitation_email_status', 'invitation_last_error'])
        return False

    mail_cfg = EmailConfiguration.get_solo()
    ctx = {
        'name': applicant_name,
        'organization': organization_name,
        'reference_no': record.reference_no,
        'application_role': role_label,
        'role': role_context,
        'program': prog_title,
        'cohort': cohort_title,
        'support_type': prog_title,
        'subject_line': prog_title,
        'phone': phone_val,
        'availability': availability_str,
        'skills_summary': skills_str,
        'invite_url': invite_url,
        'site_name': mail_cfg.from_name or 'Beacons of Hope',
        'contact_email': mail_cfg.reply_to or mail_cfg.from_email or 'contact@beaconsofhope.org',
    }
    subject, raw_html, text_body = template.render_content(ctx)
    branded_html = render_branded_email(subject, raw_html, ctx)

    is_test_locmem = 'locmem' in getattr(settings, 'EMAIL_BACKEND', '').lower()
    model_cls = record.__class__
    rec_id = record.pk

    def _deliver_and_record():
        ok = _deliver_email_worker(
            email,
            subject,
            branded_html,
            text_body,
            sender_user=sender_user,
            max_retries=(0 if is_test_locmem else 2),
        )
        if has_invite_support:
            last_log = EmailLog.objects.filter(recipient=email, subject=subject).order_by('-id').first()
            err_msg = (last_log.error_message if last_log and not ok else '') or ''
            model_cls.objects.filter(pk=rec_id).update(
                invitation_email_status=('sent' if ok else 'failed'),
                invitation_last_error=err_msg[:500],
            )
        return ok

    if async_send and not is_test_locmem:
        if has_invite_support:
            model_cls.objects.filter(pk=rec_id).update(invitation_email_status='pending', invitation_last_error='')
        from mailer.services import submit_background_email_task
        submit_background_email_task(_deliver_and_record)
        return True
    return _deliver_and_record()


def dispatch_staff_application_alert(record, *, config=None, request=None, async_send: bool = True):
    """
    Create in-app Notifications for the configured staff roles and optionally send
    email digest/alerts to `config.staff_recipient_emails`.
    """
    from django.conf import settings
    from django.urls import reverse
    from core.models import ApplicationTypeConfig
    from mailer.services import send_templated_email
    from notifications.models import Notification

    type_key = getattr(record, 'application_type_key', 'volunteer')
    if not config:
        config = ApplicationTypeConfig.get_for_type(type_key)

    applicant_name = (
        getattr(record, 'full_name', None)
        or getattr(record, 'contact_person', None)
        or getattr(record, 'name', None)
        or 'Applicant'
    )
    email = getattr(record, 'email', '') or ''
    phone = getattr(record, 'phone', None) or getattr(record, 'phone_whatsapp', '') or ''
    role_label = config.label if config else type_key.title()

    if type_key == 'student':
        context_desc = f"{record.program.title} ({record.cohort.name if record.cohort else 'Unallocated'})"
    elif type_key in ('volunteer', 'mentor', 'intern'):
        context_desc = record.opportunity.title if record.opportunity else record.get_area_of_interest_display()
    elif type_key in ('partner', 'equipment', 'sponsor'):
        context_desc = f"{record.organization_name} — {record.get_support_type_display()}"
    else:
        context_desc = getattr(record, 'subject', 'General Enquiry')

    try:
        detail_path = reverse(
            'dashboard:application_center_detail',
            kwargs={'source_type': type_key, 'record_id': record.pk},
        )
    except Exception:
        detail_path = '/dashboard/'

    title_prefix = '[NEEDS REVIEW] ' if getattr(record, 'needs_review', False) else ''
    notif_title = f'{title_prefix}New {role_label}: {applicant_name} ({record.reference_no})'
    notif_msg = f'{applicant_name} submitted {record.reference_no} for {context_desc} -> Routed to {config.destination_list if config else type_key}.'

    roles = [r.strip() for r in ((config.notify_roles if config else 'admin,super_admin') or 'admin').split(',') if r.strip()]
    if not roles:
        roles = ['admin']
    for r_code in dict.fromkeys(roles):
        try:
            Notification.objects.create(
                is_broadcast=True,
                target_role=r_code,
                title=notif_title[:200],
                message=notif_msg,
                link_url=detail_path,
                notification_type=(Notification.TYPE_WARNING if getattr(record, 'needs_review', False) else Notification.TYPE_INFO),
            )
        except Exception:
            pass

    if config and config.send_staff_email_digest and config.staff_recipient_emails:
        base_url = getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000').rstrip('/')
        detail_url = request.build_absolute_uri(detail_path) if request else f'{base_url}{detail_path}'
        recipients = [e.strip() for e in config.staff_recipient_emails.split(',') if '@' in e]
        for staff_email in recipients:
            try:
                send_templated_email(
                    template_key='staff_application_digest',
                    recipient=staff_email,
                    context={
                        'coordinator_title': config.coordinator_title,
                        'application_role': role_label,
                        'reference_no': record.reference_no,
                        'name': applicant_name,
                        'email': email,
                        'phone': phone,
                        'role': context_desc,
                        'destination_list': config.destination_list,
                        'detail_url': detail_url,
                    },
                    async_send=async_send,
                )
            except Exception:
                pass


@transaction.atomic
def route_submission(
    form_data: dict | None = None,
    application_type: str = 'volunteer',
    *,
    request=None,
    request_user=None,
    instance=None,
    async_email: bool = True,
) -> dict:
    """
    Single central routing entry point called by every public application/intake form save path:
    1. Resolves ApplicationTypeConfig (Student, Volunteer, Mentor, Intern, Partner, Equipment, Sponsor, Enquiry).
    2. Finds or links the person's User record by verified email (and phone as secondary key) — never duplicating people.
    3. Deduplicates double submits / refreshes / retries (same person, same type, same cohort/target, still open)
       and returns `duplicate=True` with the existing open record.
    4. Saves the record in the correct destination table with status Submitted, reference number (e.g. STU-2026-XXXX),
       attached context, and initial timeline entry.
    5. Routes ambiguous items to the visible "Needs review" queue (`needs_review=True`).
    6. Triggers staff notifications, applicant confirmation/account-invite emails, AuditLog entry,
       and automatic promotion if `config.auto_approve` is enabled for that type.
    """
    from admissions.models import Cohort, TraineeApplication
    from core.models import ApplicationTypeConfig
    from notifications.models import ContactMessage
    from partnerships.models import PartnershipProposal
    from programs.models import Program
    from volunteers.models import VolunteerApplication

    ApplicationTypeConfig.seed_defaults()
    data = dict(form_data or {})
    user_actor = request_user or (request.user if (request and getattr(request, 'user', None) and request.user.is_authenticated) else None)

    raw_type = (application_type or '').strip().lower()

    # Determine email & phone from instance or form_data
    email = (
        (getattr(instance, 'email', None) if instance else None)
        or data.get('email')
        or ''
    ).strip().lower()
    phone = (
        (getattr(instance, 'phone', None) or getattr(instance, 'phone_whatsapp', None) if instance else None)
        or data.get('phone')
        or data.get('phone_whatsapp')
        or ''
    ).strip()

    matched_user = match_or_link_person(email=email, phone=phone, request_user=user_actor)
    if matched_user and not email and matched_user.email:
        email = matched_user.email.strip().lower()

    # ------------------------------------------------------------------
    # CASE A: STUDENT / TRAINEE COHORT APPLICATION
    # ------------------------------------------------------------------
    if raw_type in ('student', 'trainee', 'admissions') or isinstance(instance, TraineeApplication):
        type_key = ApplicationTypeConfig.TYPE_STUDENT
        config = ApplicationTypeConfig.get_for_type(type_key)

        program = (getattr(instance, 'program', None) if instance else None) or data.get('program')
        if isinstance(program, (int, str)) and str(program).isdigit():
            program = Program.objects.filter(pk=int(program)).first()
        cohort = (getattr(instance, 'cohort', None) if instance else None) or data.get('cohort')
        if isinstance(cohort, (int, str)) and str(cohort).isdigit():
            cohort = Cohort.objects.filter(pk=int(cohort)).first()

        if not cohort and program:
            auto_c = (
                Cohort.objects.filter(program=program, is_active=True, status=Cohort.STATUS_OPEN)
                .order_by('-start_date')
                .first()
            )
            if auto_c and auto_c.is_open_for_applications:
                cohort = auto_c

        # Deduplication check: same person (user, email, or phone), same program/cohort, still open
        open_statuses = [
            TraineeApplication.STATUS_PENDING,
            TraineeApplication.STATUS_UNDER_REVIEW,
            TraineeApplication.STATUS_MORE_INFO,
        ]
        person_q = Q()
        if matched_user:
            person_q |= Q(user=matched_user)
        if email:
            person_q |= Q(email__iexact=email)
        phone_tail = _normalize_phone_tail(phone)
        if phone_tail and len(phone_tail) == 9:
            person_q |= Q(phone_whatsapp__endswith=phone_tail)

        if person_q:
            dup_qs = TraineeApplication.objects.filter(person_q, status__in=open_statuses, is_deleted=False)
            if cohort:
                dup_qs = dup_qs.filter(cohort=cohort)
            elif program:
                dup_qs = dup_qs.filter(program=program)
            if instance and instance.pk:
                dup_qs = dup_qs.exclude(pk=instance.pk)
            existing = dup_qs.order_by('-applied_at').first()
            if existing:
                return {
                    'created': False,
                    'duplicate': True,
                    'record': existing,
                    'reference_no': existing.reference_no,
                    'application_type': type_key,
                    'destination_list': config.destination_list,
                    'message': f'You already have an application in progress ({existing.reference_no}) for this pathway/cohort.',
                }

        if instance is None:
            instance = TraineeApplication(
                full_name=(data.get('full_name') or '').strip(),
                email=email,
                phone_whatsapp=phone[:25],
                age=int(data.get('age') or 20),
                gender=data.get('gender') or TraineeApplication.GENDER_FEMALE,
                sub_county_ward=(data.get('sub_county_ward') or 'Kisii County').strip(),
                guardian_name_contact=(data.get('guardian_name_contact') or 'On file').strip(),
                program=program,
                cohort=cohort,
                education_background=(data.get('education_background') or '').strip(),
                motivation_statement=(data.get('motivation_statement') or '').strip(),
                has_computer_access=bool(data.get('has_computer_access')),
            )
        else:
            instance.email = email
            if cohort and not instance.cohort_id:
                instance.cohort = cohort

        if matched_user and not instance.user_id:
            instance.user = matched_user

        if not instance.cohort_id:
            instance.needs_review = True
            instance.review_reason = 'No open cohort assigned — needs manual cohort allocation.'

        instance.append_timeline(
            TraineeApplication.STATUS_PENDING,
            actor_name=(matched_user.username if matched_user else instance.full_name),
            note=f'Submitted student application for {instance.program.title if instance.program else "Pathway"}.',
        )
        instance.save()
        record = instance

    # ------------------------------------------------------------------
    # CASE B: VOLUNTEER, MENTOR, OR INTERN APPLICATION
    # ------------------------------------------------------------------
    elif raw_type in ('volunteer', 'mentor', 'intern') or isinstance(instance, VolunteerApplication):
        app_role = (
            (getattr(instance, 'application_role', None) if instance else None)
            or data.get('application_role')
            or raw_type
            or VolunteerApplication.ROLE_VOLUNTEER
        ).strip().lower()
        app_type_field = (
            (getattr(instance, 'applicant_type', None) if instance else None)
            or data.get('applicant_type')
            or VolunteerApplication.TYPE_LOCAL
        ).strip().lower()

        if app_type_field == VolunteerApplication.TYPE_MENTOR or app_role == VolunteerApplication.ROLE_MENTOR or raw_type == 'mentor':
            type_key = ApplicationTypeConfig.TYPE_MENTOR
            canonical_role = VolunteerApplication.ROLE_MENTOR
        elif app_type_field == VolunteerApplication.TYPE_INTERN or app_role == VolunteerApplication.ROLE_INTERN or raw_type == 'intern':
            type_key = ApplicationTypeConfig.TYPE_INTERN
            canonical_role = VolunteerApplication.ROLE_INTERN
        else:
            type_key = ApplicationTypeConfig.TYPE_VOLUNTEER
            canonical_role = VolunteerApplication.ROLE_VOLUNTEER

        config = ApplicationTypeConfig.get_for_type(type_key)
        opp = (getattr(instance, 'opportunity', None) if instance else None) or data.get('opportunity')

        open_statuses = [
            VolunteerApplication.STATUS_PENDING,
            VolunteerApplication.STATUS_UNDER_REVIEW,
            VolunteerApplication.STATUS_MORE_INFO,
        ]
        person_q = Q()
        if matched_user:
            person_q |= Q(user=matched_user)
        if email:
            person_q |= Q(email__iexact=email)
        phone_tail = _normalize_phone_tail(phone)
        if phone_tail and len(phone_tail) == 9:
            person_q |= Q(phone__endswith=phone_tail)

        if person_q:
            dup_qs = VolunteerApplication.objects.filter(
                person_q,
                application_role=canonical_role,
                status__in=open_statuses,
                is_deleted=False,
            )
            if opp:
                dup_qs = dup_qs.filter(opportunity=opp)
            if instance and instance.pk:
                dup_qs = dup_qs.exclude(pk=instance.pk)
            existing = dup_qs.order_by('-created_at').first()
            if existing:
                return {
                    'created': False,
                    'duplicate': True,
                    'record': existing,
                    'reference_no': existing.reference_no,
                    'application_type': type_key,
                    'destination_list': config.destination_list,
                    'message': f'You already have a {config.label} application in progress ({existing.reference_no}).',
                }

        today = timezone.localdate()
        if instance is None:
            instance = VolunteerApplication(
                application_role=canonical_role,
                opportunity=opp,
                full_name=(data.get('full_name') or '').strip(),
                email=email,
                phone=phone[:30],
                country_of_origin=(data.get('country_of_origin') or 'Kenya').strip(),
                applicant_type=app_type_field,
                area_of_interest=(data.get('area_of_interest') or 'Community Welfare & Youth Empowerment').strip(),
                skills_summary=(data.get('skills_summary') or '').strip(),
                available_start_date=data.get('available_start_date') or today,
                available_end_date=data.get('available_end_date') or (today + timedelta(days=90)),
                needs_accommodation=bool(data.get('needs_accommodation')),
            )
        else:
            instance.application_role = canonical_role
            instance.email = email

        if matched_user and not instance.user_id:
            instance.user = matched_user

        instance.append_timeline(
            VolunteerApplication.STATUS_PENDING,
            actor_name=(matched_user.username if matched_user else instance.full_name),
            note=f'Submitted {config.label} application ({instance.get_area_of_interest_display()}).',
        )
        instance.save()
        record = instance

    # ------------------------------------------------------------------
    # CASE C: PARTNERSHIP, EQUIPMENT PROPOSAL, OR SPONSORSHIP REQUEST
    # ------------------------------------------------------------------
    elif raw_type in ('partner', 'equipment', 'sponsor', 'partnership') or isinstance(instance, PartnershipProposal):
        support_type_val = (
            (getattr(instance, 'support_type', None) if instance else None)
            or data.get('support_type')
            or ''
        ).strip()
        org_type_val = (
            (getattr(instance, 'org_type', None) if instance else None)
            or data.get('org_type')
            or PartnershipProposal.ORG_NGO
        ).strip()
        details_val = (
            (getattr(instance, 'proposal_details', None) if instance else None)
            or data.get('proposal_details')
            or ''
        ).strip()
        org_name_val = (
            (getattr(instance, 'organization_name', None) if instance else None)
            or data.get('organization_name')
            or ''
        ).strip()

        if raw_type in (
            PartnershipProposal.CATEGORY_PARTNER,
            PartnershipProposal.CATEGORY_EQUIPMENT,
            PartnershipProposal.CATEGORY_SPONSOR,
        ) and raw_type != 'partner':
            cat_key = raw_type
            needs_rev, rev_reason = False, ''
        else:
            cat_key, needs_rev, rev_reason = PartnershipProposal.classify_proposal_category(
                support_type_val, org_type_val, details_val
            )

        type_key = cat_key
        config = ApplicationTypeConfig.get_for_type(type_key)

        open_statuses = [
            PartnershipProposal.STATUS_NEW,
            PartnershipProposal.STATUS_REVIEW,
            PartnershipProposal.STATUS_MORE_INFO,
        ]
        person_q = Q()
        if matched_user:
            person_q |= Q(user=matched_user)
        if email:
            person_q |= Q(email__iexact=email)
        if person_q:
            dup_qs = PartnershipProposal.objects.filter(
                person_q,
                proposal_category=cat_key,
                organization_name__iexact=org_name_val,
                status__in=open_statuses,
                is_deleted=False,
            )
            if instance and instance.pk:
                dup_qs = dup_qs.exclude(pk=instance.pk)
            existing = dup_qs.order_by('-submitted_at').first()
            if existing:
                return {
                    'created': False,
                    'duplicate': True,
                    'record': existing,
                    'reference_no': existing.reference_no,
                    'application_type': type_key,
                    'destination_list': config.destination_list,
                    'message': f'You already have a {config.label} proposal in progress ({existing.reference_no}).',
                }

        if instance is None:
            instance = PartnershipProposal(
                proposal_category=cat_key,
                organization_name=org_name_val,
                contact_person=(data.get('contact_person') or '').strip(),
                email=email,
                phone=phone[:30],
                website=(data.get('website') or '').strip(),
                org_type=org_type_val,
                support_type=support_type_val,
                proposal_details=details_val,
            )
        else:
            instance.proposal_category = cat_key
            instance.email = email

        if matched_user and not instance.user_id:
            instance.user = matched_user
        if needs_rev:
            instance.needs_review = True
            instance.review_reason = rev_reason

        instance.append_timeline(
            PartnershipProposal.STATUS_NEW,
            actor_name=(matched_user.username if matched_user else instance.contact_person),
            note=f'Submitted {config.label} proposal for {instance.organization_name} ({instance.get_support_type_display()}).',
        )
        instance.save()
        record = instance

    # ------------------------------------------------------------------
    # CASE D: GENERAL ENQUIRY / CONTACT MESSAGE (OR UNCLASSIFIED -> NEEDS REVIEW)
    # ------------------------------------------------------------------
    else:
        type_key = ApplicationTypeConfig.TYPE_ENQUIRY
        config = ApplicationTypeConfig.get_for_type(type_key)
        subject_val = ((getattr(instance, 'subject', None) if instance else None) or data.get('subject') or 'General Community Inquiry').strip()
        msg_val = ((getattr(instance, 'message', None) if instance else None) or data.get('message') or '').strip()
        name_val = ((getattr(instance, 'name', None) if instance else None) or data.get('name') or '').strip()

        # Deduplicate identical open enquiry from same email + subject
        if email:
            dup_qs = ContactMessage.objects.filter(
                email__iexact=email,
                subject__iexact=subject_val,
                message__iexact=msg_val,
                status=ContactMessage.STATUS_SUBMITTED,
                is_deleted=False,
            )
            if instance and instance.pk:
                dup_qs = dup_qs.exclude(pk=instance.pk)
            existing = dup_qs.order_by('-created_at').first()
            if existing:
                return {
                    'created': False,
                    'duplicate': True,
                    'record': existing,
                    'reference_no': existing.reference_no,
                    'application_type': type_key,
                    'destination_list': config.destination_list,
                    'message': f'We have already received your enquiry ({existing.reference_no}) and our team is reviewing it.',
                }

        needs_rev, detected_t, rev_reason = ContactMessage.detect_application_intent(subject_val, msg_val)
        if raw_type not in ('enquiry', 'contact', '') and raw_type not in dict(ApplicationTypeConfig.TYPE_CHOICES):
            needs_rev = True
            rev_reason = f'Unrecognized application type "{raw_type}" routed to Needs Review queue.'

        if instance is None:
            instance = ContactMessage(
                name=name_val,
                email=email,
                phone=phone[:50],
                subject=subject_val,
                message=msg_val,
                ip_address=(request.META.get('REMOTE_ADDR') if request else data.get('ip_address')),
            )
        else:
            instance.email = email

        if matched_user and not instance.user_id:
            instance.user = matched_user
        instance.needs_review = needs_rev
        instance.detected_type = detected_t
        instance.review_reason = rev_reason
        instance.append_timeline(
            ContactMessage.STATUS_SUBMITTED,
            actor_name=(matched_user.username if matched_user else instance.name),
            note=f'Submitted enquiry "{subject_val}".' + (f' Flagged for review ({rev_reason})' if needs_rev else ''),
        )
        instance.save()
        record = instance

    # Audit log
    AuditLog.log(
        'APPLICATION_ROUTED',
        actor=matched_user,
        target_model=record.__class__.__name__,
        target_id=record.pk,
        details=(
            f'Routed {config.label if config else type_key} submission {record.reference_no} '
            f'to "{config.destination_list if config else type_key}" '
            f'(user_id={getattr(record, "user_id", None)}, needs_review={getattr(record, "needs_review", False)})'
        ),
        new_values={
            'reference_no': record.reference_no,
            'application_type': type_key,
            'needs_review': getattr(record, 'needs_review', False),
        },
        request=request,
    )

    # Staff notifications & optional staff email digest
    dispatch_staff_application_alert(record, config=config, request=request, async_send=async_email)

    # Applicant instant confirmation / single-use account invitation email
    dispatch_application_invitation_or_confirm(record, config=config, request=request, async_send=async_email)

    # Automatic approval if enabled for this application type and not flagged for review
    auto_promoted = False
    if config and config.auto_approve and not getattr(record, 'needs_review', False) and type_key != ApplicationTypeConfig.TYPE_ENQUIRY:
        transition_application_status(
            record,
            'accepted',
            actor=None,
            feedback='Automatically approved via Application Type Automation Settings.',
            request=request,
            async_email=async_email,
        )
        auto_promoted = True

    return {
        'created': True,
        'duplicate': False,
        'auto_promoted': auto_promoted,
        'record': record,
        'reference_no': record.reference_no,
        'application_type': type_key,
        'destination_list': config.destination_list if config else type_key,
        'message': f'Your {config.label if config else type_key} submission ({record.reference_no}) has been received.',
    }


@transaction.atomic
def transition_application_status(
    record,
    new_status: str,
    *,
    actor: User | None = None,
    feedback: str = '',
    cohort=None,
    request=None,
    async_email: bool = True,
) -> dict:
    """
    Central, idempotent lifecycle transition service for Part 3 & Part 4:
    - Handles Acceptance/Approval, Under Review, Request More Info, Waitlist, Rejection/Decline, and Withdrawal.
    - On Acceptance/Approval:
      * Promotes the person into the active list (Students/Trainees with cohort seat count updated;
        Volunteers; Mentors; Interns; Partners with PartnerOrganization created/activated; Sponsors).
      * Links or updates the User & Profile, assigns the matching Django Group and permissions via `place_user()`,
        and unlocks their Member Portal content.
      * Sends the acceptance email with next steps (start date, login link, documents to bring) and in-app notification.
    - On Rejection, Waitlist, or Withdrawal:
      * Keeps the record in history (never deletes), removes from active lists if they have no other accepted
        record of that type, updates cohort seat counts, and notifies the applicant.
    - Fully idempotent: approving an already-accepted application with the same cohort changes nothing.
    """
    from django.conf import settings
    from django.urls import reverse
    from admissions.models import Cohort, TraineeApplication
    from core.models import ApplicationTypeConfig
    from mailer.services import send_templated_email
    from notifications.models import ContactMessage, Notification
    from partnerships.models import PartnerOrganization, PartnershipProposal
    from volunteers.models import VolunteerApplication

    type_key = getattr(record, 'application_type_key', 'volunteer')
    config = ApplicationTypeConfig.get_for_type(type_key)
    now = timezone.now()
    actor_name = actor.username if actor else 'System (Auto-Approve)'
    raw_target = (new_status or '').strip().lower()

    # Map canonical status per model
    if isinstance(record, TraineeApplication):
        status_map = {
            'approve': TraineeApplication.STATUS_ACCEPTED,
            'approved': TraineeApplication.STATUS_ACCEPTED,
            'accepted': TraineeApplication.STATUS_ACCEPTED,
            'reject': TraineeApplication.STATUS_REJECTED,
            'rejected': TraineeApplication.STATUS_REJECTED,
            'declined': TraineeApplication.STATUS_REJECTED,
            'waitlist': TraineeApplication.STATUS_WAITLISTED,
            'waitlisted': TraineeApplication.STATUS_WAITLISTED,
            'under_review': TraineeApplication.STATUS_UNDER_REVIEW,
            'more_info': TraineeApplication.STATUS_MORE_INFO,
            'withdrawn': TraineeApplication.STATUS_WITHDRAWN,
            'pending': TraineeApplication.STATUS_PENDING,
        }
        canonical_status = status_map.get(raw_target, raw_target)
        is_accept = canonical_status == TraineeApplication.STATUS_ACCEPTED
        is_negative = canonical_status in (TraineeApplication.STATUS_REJECTED, TraineeApplication.STATUS_WITHDRAWN, TraineeApplication.STATUS_WAITLISTED)
    elif isinstance(record, VolunteerApplication):
        status_map = {
            'approve': VolunteerApplication.STATUS_APPROVED,
            'approved': VolunteerApplication.STATUS_APPROVED,
            'accepted': VolunteerApplication.STATUS_APPROVED,
            'reject': VolunteerApplication.STATUS_DECLINED,
            'rejected': VolunteerApplication.STATUS_DECLINED,
            'declined': VolunteerApplication.STATUS_DECLINED,
            'waitlist': VolunteerApplication.STATUS_WAITLISTED,
            'waitlisted': VolunteerApplication.STATUS_WAITLISTED,
            'under_review': VolunteerApplication.STATUS_UNDER_REVIEW,
            'more_info': VolunteerApplication.STATUS_MORE_INFO,
            'withdrawn': VolunteerApplication.STATUS_WITHDRAWN,
            'pending': VolunteerApplication.STATUS_PENDING,
        }
        canonical_status = status_map.get(raw_target, raw_target)
        is_accept = canonical_status == VolunteerApplication.STATUS_APPROVED
        is_negative = canonical_status in (VolunteerApplication.STATUS_DECLINED, VolunteerApplication.STATUS_WITHDRAWN, VolunteerApplication.STATUS_WAITLISTED)
    elif isinstance(record, PartnershipProposal):
        status_map = {
            'approve': PartnershipProposal.STATUS_ACCEPTED,
            'approved': PartnershipProposal.STATUS_ACCEPTED,
            'accepted': PartnershipProposal.STATUS_ACCEPTED,
            'partner_onboarded': PartnershipProposal.STATUS_ONBOARDED,
            'onboarded': PartnershipProposal.STATUS_ONBOARDED,
            'completed': PartnershipProposal.STATUS_COMPLETED,
            'reject': PartnershipProposal.STATUS_DECLINED,
            'rejected': PartnershipProposal.STATUS_DECLINED,
            'declined': PartnershipProposal.STATUS_DECLINED,
            'waitlist': PartnershipProposal.STATUS_WAITLISTED,
            'waitlisted': PartnershipProposal.STATUS_WAITLISTED,
            'under_review': PartnershipProposal.STATUS_REVIEW,
            'more_info': PartnershipProposal.STATUS_MORE_INFO,
            'withdrawn': PartnershipProposal.STATUS_WITHDRAWN,
            'new': PartnershipProposal.STATUS_NEW,
        }
        canonical_status = status_map.get(raw_target, raw_target)
        is_accept = canonical_status in (PartnershipProposal.STATUS_ACCEPTED, PartnershipProposal.STATUS_ONBOARDED, PartnershipProposal.STATUS_COMPLETED)
        is_negative = canonical_status in (PartnershipProposal.STATUS_DECLINED, PartnershipProposal.STATUS_WITHDRAWN, PartnershipProposal.STATUS_WAITLISTED)
    else:
        status_map = {
            'approve': ContactMessage.STATUS_RESPONDED,
            'responded': ContactMessage.STATUS_RESPONDED,
            'under_review': ContactMessage.STATUS_UNDER_REVIEW,
            'archived': ContactMessage.STATUS_ARCHIVED,
            'submitted': ContactMessage.STATUS_SUBMITTED,
        }
        canonical_status = status_map.get(raw_target, raw_target)
        is_accept = canonical_status == ContactMessage.STATUS_RESPONDED
        is_negative = canonical_status == ContactMessage.STATUS_ARCHIVED

    old_status = record.status
    old_cohort = getattr(record, 'cohort', None)

    # Idempotency check
    cohort_unchanged = (cohort is None) or (old_cohort and old_cohort.id == getattr(cohort, 'id', cohort))
    if old_status == canonical_status and cohort_unchanged and not feedback:
        return {'changed': False, 'record': record, 'old_status': old_status, 'new_status': canonical_status}

    record.status = canonical_status
    if hasattr(record, 'needs_review') and is_accept:
        record.needs_review = False
    if hasattr(record, 'reviewed_at'):
        record.reviewed_at = now
    if hasattr(record, 'reviewed_by') and actor:
        record.reviewed_by = actor

    if feedback:
        if hasattr(record, 'admin_feedback'):
            record.admin_feedback = feedback
        elif hasattr(record, 'admin_notes'):
            record.admin_notes = feedback
        elif hasattr(record, 'replied_message'):
            record.replied_message = feedback
            record.replied_at = now
        if hasattr(record, 'append_internal_note'):
            record.append_internal_note(actor_name, feedback)

    # Handle Student Cohort Assignment & Seat Count Sync
    if isinstance(record, TraineeApplication):
        if cohort:
            if isinstance(cohort, (int, str)) and str(cohort).isdigit():
                cohort = Cohort.objects.filter(pk=int(cohort)).first()
            if cohort:
                record.cohort = cohort
        elif is_accept and not record.cohort_id:
            auto_cohort = (
                Cohort.objects.filter(program=record.program, is_active=True, status=Cohort.STATUS_OPEN)
                .order_by('-start_date')
                .first()
            )
            if auto_cohort:
                record.cohort = auto_cohort

    # Link User if one exists by email/phone
    email = (getattr(record, 'email', '') or '').strip().lower()
    phone = getattr(record, 'phone', None) or getattr(record, 'phone_whatsapp', '') or ''
    target_user = getattr(record, 'user', None) or match_or_link_person(email=email, phone=phone)
    if target_user and getattr(record, 'user_id', None) != target_user.id:
        record.user = target_user

    # Handle PartnerOrganization promotion when PartnershipProposal is accepted/onboarded
    if isinstance(record, PartnershipProposal) and is_accept:
        tier_map = {
            PartnershipProposal.CATEGORY_EQUIPMENT: PartnerOrganization.TIER_TECH,
            PartnershipProposal.CATEGORY_SPONSOR: PartnerOrganization.TIER_ANCHOR,
            PartnershipProposal.CATEGORY_PARTNER: (
                PartnerOrganization.TIER_ACADEMIC
                if record.org_type == PartnershipProposal.ORG_SCHOOL
                else PartnerOrganization.TIER_COMMUNITY
            ),
        }
        target_tier = tier_map.get(record.proposal_category, PartnerOrganization.TIER_COMMUNITY)
        p_org = record.partner_organization or PartnerOrganization.objects.filter(name__iexact=record.organization_name).first()
        if not p_org:
            p_org = PartnerOrganization.objects.create(
                name=record.organization_name,
                tier=target_tier,
                website_url=record.website or '',
                description=record.proposal_details[:600],
                is_active=True,
            )
        else:
            if not p_org.is_active:
                p_org.is_active = True
                p_org.save(update_fields=['is_active'])
        record.partner_organization = p_org

    if hasattr(record, 'append_timeline'):
        record.append_timeline(canonical_status, actor_name=actor_name, note=feedback or f'Status updated from {old_status} to {canonical_status}.')

    record.save()

    if isinstance(record, TraineeApplication):
        if old_cohort and old_cohort.id != record.cohort_id:
            sync_cohort_seat_count(old_cohort)
        if record.cohort:
            sync_cohort_seat_count(record.cohort)

    # Promote or sync User Profile & Groups via place_user
    if target_user:
        prof, _ = Profile.objects.get_or_create(user=target_user)
        placement_type_map = {
            'student': Profile.TYPE_STUDENT,
            'volunteer': Profile.TYPE_VOLUNTEER,
            'mentor': Profile.TYPE_MENTOR,
            'intern': Profile.TYPE_INTERN,
            'partner': Profile.TYPE_PARTNER,
            'equipment': Profile.TYPE_PARTNER,
            'sponsor': Profile.TYPE_DONOR,
        }
        mapped_user_type = placement_type_map.get(type_key)
        if is_accept and mapped_user_type:
            if prof.status != Profile.STATUS_APPROVED:
                prof.status = Profile.STATUS_APPROVED
                prof.approved_by = actor
                prof.approved_at = now
                prof._skip_status_emails = True
                prof.save(update_fields=['status', 'approved_by', 'approved_at', 'updated_at'])
            place_user(
                target_user,
                actor=actor,
                new_user_type=(mapped_user_type if not prof.user_type else None),
                cohort=getattr(record, 'cohort', None),
                program=getattr(record, 'program', None),
                send_notifications=False,
                request=request,
            )
            # If user already had another primary type, ensure this additional role flag & group are also active
            prof.refresh_from_db()
            flag_map = {
                Profile.TYPE_STUDENT: 'is_student',
                Profile.TYPE_VOLUNTEER: 'is_volunteer',
                Profile.TYPE_MENTOR: 'is_mentor',
                Profile.TYPE_INTERN: 'is_intern',
                Profile.TYPE_DONOR: 'is_donor',
                Profile.TYPE_PARTNER: 'is_partner',
            }
            flag_attr = flag_map.get(mapped_user_type)
            if flag_attr and not getattr(prof, flag_attr, False):
                setattr(prof, flag_attr, True)
                if not prof.user_type:
                    prof.user_type = mapped_user_type
                prof.save(update_fields=[flag_attr, 'user_type', 'updated_at'])
            grp_name = TYPE_GROUP_NAMES.get(mapped_user_type)
            if grp_name:
                grp, _ = Group.objects.get_or_create(name=grp_name)
                target_user.groups.add(grp)

        elif is_negative and mapped_user_type:
            # If rejected/withdrawn/waitlisted, check if they have any other accepted application of this type;
            # if not, clear the active role flag and group while keeping the historical record.
            q_ue = Q(user=target_user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
            still_active = False
            if mapped_user_type == Profile.TYPE_STUDENT:
                still_active = TraineeApplication.objects.filter(q_ue, status=TraineeApplication.STATUS_ACCEPTED, is_deleted=False).exists()
            elif mapped_user_type in (Profile.TYPE_VOLUNTEER, Profile.TYPE_MENTOR, Profile.TYPE_INTERN):
                role_c = (
                    VolunteerApplication.ROLE_MENTOR
                    if mapped_user_type == Profile.TYPE_MENTOR
                    else (VolunteerApplication.ROLE_INTERN if mapped_user_type == Profile.TYPE_INTERN else VolunteerApplication.ROLE_VOLUNTEER)
                )
                still_active = VolunteerApplication.objects.filter(
                    q_ue, application_role=role_c, status=VolunteerApplication.STATUS_APPROVED, is_deleted=False
                ).exists()
            elif mapped_user_type == Profile.TYPE_PARTNER:
                still_active = PartnershipProposal.objects.filter(
                    q_ue,
                    status__in=[PartnershipProposal.STATUS_ACCEPTED, PartnershipProposal.STATUS_ONBOARDED, PartnershipProposal.STATUS_COMPLETED],
                    is_deleted=False,
                ).exists()

            if not still_active:
                flag_map = {
                    Profile.TYPE_STUDENT: 'is_student',
                    Profile.TYPE_VOLUNTEER: 'is_volunteer',
                    Profile.TYPE_MENTOR: 'is_mentor',
                    Profile.TYPE_INTERN: 'is_intern',
                    Profile.TYPE_PARTNER: 'is_partner',
                }
                flag_attr = flag_map.get(mapped_user_type)
                if flag_attr and getattr(prof, flag_attr, False):
                    setattr(prof, flag_attr, False)
                    prof.save(update_fields=[flag_attr, 'updated_at'])
                grp_name = TYPE_GROUP_NAMES.get(mapped_user_type)
                if grp_name:
                    target_user.groups.filter(name=grp_name).delete()

    # Audit log
    AuditLog.log(
        'APPLICATION_STATUS_TRANSITION',
        actor=actor,
        target_model=record.__class__.__name__,
        target_id=record.pk,
        details=f'Transitioned {record.reference_no} ({type_key}) status: {old_status} -> {canonical_status}',
        old_values={'status': old_status},
        new_values={'status': canonical_status, 'feedback': feedback},
        request=request,
    )

    # Applicant in-app notification & status email
    applicant_name = (
        getattr(record, 'full_name', None)
        or getattr(record, 'contact_person', None)
        or getattr(record, 'name', None)
        or 'Applicant'
    )
    role_label = config.label if config else type_key.title()

    if target_user:
        try:
            Notification.create_for_user(
                user=target_user,
                title=f'Application {record.reference_no} — {record.get_status_display()}',
                message=(
                    f'Your {role_label} application ({record.reference_no}) is now marked as '
                    f'{record.get_status_display()}. {feedback}'.strip()
                ),
                link_url='/accounts/portal/',
                notification_type=(Notification.TYPE_SUCCESS if is_accept else Notification.TYPE_INFO),
            )
        except Exception:
            pass

    if email and type_key != ApplicationTypeConfig.TYPE_ENQUIRY:
        base_url = getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000').rstrip('/')
        login_path = reverse('accounts:login')
        login_url = request.build_absolute_uri(login_path) if request else f'{base_url}{login_path}'

        if is_accept:
            tpl_key = (config.tpl_accepted if config else '') or 'application_accepted_next_steps'
        elif canonical_status == 'waitlisted':
            tpl_key = (config.tpl_waitlisted if config else '') or 'application_waitlisted'
        elif canonical_status == 'more_info':
            tpl_key = (config.tpl_more_info if config else '') or 'application_more_info_requested'
        elif canonical_status == 'under_review':
            tpl_key = (config.tpl_under_review if config else '') or 'application_under_review'
        else:
            tpl_key = (config.tpl_rejected if config else '') or 'application_rejected'

        if isinstance(record, TraineeApplication):
            role_ctx = record.program.title if record.program else 'Training Pathway'
            cohort_ctx = record.cohort.name if record.cohort else 'Upcoming Cohort'
            start_d = (
                record.cohort.start_date.strftime('%b %d, %Y')
                if (record.cohort and record.cohort.start_date)
                else 'To Be Announced'
            )
            docs_ctx = 'National ID / Birth Certificate, Academic Certificate/Result Slip, and 2 Passport Photos'
        elif isinstance(record, VolunteerApplication):
            role_ctx = record.opportunity.title if record.opportunity else record.get_area_of_interest_display()
            cohort_ctx = f'{role_label} Roster'
            start_d = record.available_start_date.strftime('%b %d, %Y') if record.available_start_date else 'Immediate'
            docs_ctx = 'National ID / Passport and signed Volunteer/Mentor Code of Conduct'
        else:
            role_ctx = f'{record.organization_name} ({record.get_support_type_display()})'
            cohort_ctx = 'Institutional Partners Directory'
            start_d = 'Immediate Onboarding'
            docs_ctx = 'Partnership MOU / Equipment Handover Inventory Schedule'

        try:
            send_templated_email(
                template_key=tpl_key,
                recipient=email,
                context={
                    'name': applicant_name,
                    'reference_no': record.reference_no,
                    'application_role': role_label,
                    'role': role_ctx,
                    'program': role_ctx,
                    'cohort': cohort_ctx,
                    'start_date': start_d,
                    'login_url': login_url,
                    'documents_to_bring': docs_ctx,
                    'status': record.get_status_display(),
                    'feedback': feedback,
                },
                async_send=async_email,
            )
        except Exception:
            pass

    return {
        'changed': True,
        'record': record,
        'old_status': old_status,
        'new_status': canonical_status,
        'is_accept': is_accept,
    }


@transaction.atomic
def reclassify_application(
    record,
    new_type_key: str,
    *,
    actor: User | None = None,
    note: str = '',
    request=None,
) -> dict:
    """
    One-click reclassification engine:
    Moves an application or "Needs review" submission from its current type/table to `new_type_key`
    (`student`, `volunteer`, `mentor`, `intern`, `partner`, `equipment`, `sponsor`), keeping full history,
    updating `place_user()` if the linked user is approved, and logging the change in `AuditLog`.
    """
    from admissions.models import Cohort, TraineeApplication
    from core.models import ApplicationTypeConfig
    from notifications.models import ContactMessage
    from partnerships.models import PartnershipProposal
    from programs.models import Program
    from volunteers.models import VolunteerApplication

    target_type = (new_type_key or '').strip().lower()
    old_type = getattr(record, 'application_type_key', 'unknown')
    old_ref = getattr(record, 'reference_no', f'#{record.pk}')
    actor_name = actor.username if actor else 'Admin'
    config = ApplicationTypeConfig.get_for_type(target_type)

    # 1. Same-table reclassification inside VolunteerApplication (volunteer <-> mentor <-> intern)
    if isinstance(record, VolunteerApplication) and target_type in ('volunteer', 'mentor', 'intern'):
        role_map = {
            'volunteer': (VolunteerApplication.ROLE_VOLUNTEER, VolunteerApplication.TYPE_LOCAL),
            'mentor': (VolunteerApplication.ROLE_MENTOR, VolunteerApplication.TYPE_MENTOR),
            'intern': (VolunteerApplication.ROLE_INTERN, VolunteerApplication.TYPE_INTERN),
        }
        new_role, new_app_type = role_map[target_type]
        record.application_role = new_role
        if target_type in ('mentor', 'intern') or record.applicant_type in (
            VolunteerApplication.TYPE_MENTOR,
            VolunteerApplication.TYPE_INTERN,
        ):
            record.applicant_type = new_app_type
        record.needs_review = False
        record.review_reason = ''
        record.append_timeline(
            record.status,
            actor_name=actor_name,
            note=f'Reclassified from {old_type} to {target_type}. {note}'.strip(),
        )
        record.save()
        new_record = record

    # 2. Same-table reclassification inside PartnershipProposal (partner <-> equipment <-> sponsor)
    elif isinstance(record, PartnershipProposal) and target_type in ('partner', 'equipment', 'sponsor'):
        record.proposal_category = target_type
        record.needs_review = False
        record.review_reason = ''
        record.append_timeline(
            record.status,
            actor_name=actor_name,
            note=f'Reclassified from {old_type} to {target_type}. {note}'.strip(),
        )
        record.save()
        new_record = record

    # 3. Cross-table reclassification (e.g. ContactMessage / Needs Review -> Volunteer/Mentor/Intern/Student/Partner, or Volunteer <-> Student)
    else:
        full_name = (
            getattr(record, 'full_name', None)
            or getattr(record, 'contact_person', None)
            or getattr(record, 'name', None)
            or 'Applicant'
        )
        email = (getattr(record, 'email', '') or '').strip().lower()
        phone = (getattr(record, 'phone', None) or getattr(record, 'phone_whatsapp', '') or '+254700000000').strip()
        summary_text = (
            getattr(record, 'skills_summary', None)
            or getattr(record, 'motivation_statement', None)
            or getattr(record, 'proposal_details', None)
            or getattr(record, 'message', None)
            or 'Reclassified application'
        )
        linked_user = getattr(record, 'user', None) or match_or_link_person(email=email, phone=phone)
        prior_timeline = list(getattr(record, 'status_timeline', None) or [])

        if target_type == 'student':
            prog = Program.objects.filter(is_active=True).order_by('order', 'id').first() or Program.objects.first()
            cohort = (
                Cohort.objects.filter(program=prog, is_active=True, status=Cohort.STATUS_OPEN).order_by('-start_date').first()
                if prog else None
            )
            new_record = TraineeApplication(
                user=linked_user,
                full_name=full_name,
                email=email,
                phone_whatsapp=phone[:25],
                age=21,
                gender=TraineeApplication.GENDER_OTHER,
                sub_county_ward='Kisii County',
                guardian_name_contact='On file',
                program=prog,
                cohort=cohort,
                education_background='Reclassified from ' + old_ref,
                motivation_statement=summary_text,
                status=TraineeApplication.STATUS_PENDING,
                status_timeline=prior_timeline,
            )
            new_record.append_timeline(
                TraineeApplication.STATUS_PENDING,
                actor_name=actor_name,
                note=f'Reclassified from {old_type} ({old_ref}) to Student / Trainee. {note}'.strip(),
            )
            new_record.save()

        elif target_type in ('volunteer', 'mentor', 'intern'):
            role_map = {
                'volunteer': (VolunteerApplication.ROLE_VOLUNTEER, VolunteerApplication.TYPE_LOCAL),
                'mentor': (VolunteerApplication.ROLE_MENTOR, VolunteerApplication.TYPE_MENTOR),
                'intern': (VolunteerApplication.ROLE_INTERN, VolunteerApplication.TYPE_INTERN),
            }
            new_role, new_app_type = role_map[target_type]
            today = timezone.localdate()
            new_record = VolunteerApplication(
                user=linked_user,
                application_role=new_role,
                full_name=full_name,
                email=email,
                phone=phone[:30],
                country_of_origin='Kenya',
                applicant_type=new_app_type,
                area_of_interest=getattr(record, 'subject', None) or 'Community Welfare & Youth Empowerment',
                skills_summary=summary_text,
                available_start_date=today,
                available_end_date=today + timedelta(days=90),
                status=VolunteerApplication.STATUS_PENDING,
                status_timeline=prior_timeline,
            )
            new_record.append_timeline(
                VolunteerApplication.STATUS_PENDING,
                actor_name=actor_name,
                note=f'Reclassified from {old_type} ({old_ref}) to {target_type.title()}. {note}'.strip(),
            )
            new_record.save()

        elif target_type in ('partner', 'equipment', 'sponsor'):
            support_defaults = {
                'equipment': 'Donate Hardware (Laptops, Solar, Drip Kits)',
                'sponsor': 'Sponsor a Youth / Agriculture Cohort',
                'partner': 'Strategic Curriculum & Research Collaboration',
            }
            new_record = PartnershipProposal(
                user=linked_user,
                proposal_category=target_type,
                organization_name=getattr(record, 'organization_name', None) or f'{full_name} Organization',
                contact_person=full_name,
                email=email,
                phone=phone[:30],
                org_type=PartnershipProposal.ORG_NGO,
                support_type=support_defaults.get(target_type, 'Strategic Curriculum & Research Collaboration'),
                proposal_details=summary_text,
                status=PartnershipProposal.STATUS_NEW,
                status_timeline=prior_timeline,
            )
            new_record.append_timeline(
                PartnershipProposal.STATUS_NEW,
                actor_name=actor_name,
                note=f'Reclassified from {old_type} ({old_ref}) to {config.label if config else target_type}. {note}'.strip(),
            )
            new_record.save()
        else:
            raise ValueError(f'Unsupported reclassification target type: {target_type}')

        # Archive old record from active view with pointer to new reference number (never deleting data)
        record.reclassified_to = new_record.reference_no
        record.needs_review = False
        if isinstance(record, ContactMessage):
            record.status = ContactMessage.STATUS_RECLASSIFIED
            record.is_read = True
            record.is_archived = True
            record.append_timeline(
                ContactMessage.STATUS_RECLASSIFIED,
                actor_name=actor_name,
                note=f'Reclassified to {new_record.reference_no} ({target_type}).',
            )
            record.save()
        else:
            if isinstance(record, TraineeApplication) and record.cohort:
                old_c = record.cohort
                record.soft_delete(actor=actor)
                sync_cohort_seat_count(old_c)
            else:
                record.soft_delete(actor=actor)
            record.save(update_fields=['reclassified_to', 'needs_review'])

    # If the linked user is already approved, sync their placement to the new type
    linked_user = getattr(new_record, 'user', None)
    if linked_user and hasattr(linked_user, 'profile') and linked_user.profile.is_approved:
        placement_type_map = {
            'student': Profile.TYPE_STUDENT,
            'volunteer': Profile.TYPE_VOLUNTEER,
            'mentor': Profile.TYPE_MENTOR,
            'intern': Profile.TYPE_INTERN,
            'partner': Profile.TYPE_PARTNER,
            'equipment': Profile.TYPE_PARTNER,
            'sponsor': Profile.TYPE_DONOR,
        }
        mapped_t = placement_type_map.get(target_type)
        if mapped_t:
            place_user(
                linked_user,
                actor=actor,
                new_user_type=mapped_t,
                send_notifications=False,
                request=request,
            )

    AuditLog.log(
        'APPLICATION_RECLASSIFIED',
        actor=actor,
        target_model=new_record.__class__.__name__,
        target_id=new_record.pk,
        details=f'Reclassified {old_ref} ({old_type}) -> {new_record.reference_no} ({target_type})',
        old_values={'reference_no': old_ref, 'application_type': old_type},
        new_values={'reference_no': new_record.reference_no, 'application_type': target_type},
        request=request,
    )

    return {
        'old_reference_no': old_ref,
        'old_type': old_type,
        'new_reference_no': new_record.reference_no,
        'new_type': target_type,
        'record': new_record,
    }


def process_application_reminders_and_escalations(
    *,
    actor: User | None = None,
    dry_run: bool = False,
    async_email: bool = True,
) -> dict:
    """
    Part 4 Reminders & Escalation automation:
    1. Reminds staff about applications pending more than N days (`config.reminder_pending_days`).
    2. Reminds applicants with incomplete account setup (`invitation_used_at` is null, sent > `config.reminder_incomplete_days` ago).
    3. Marks stale expired invitations (`invitation_expires_at < now` and `invitation_used_at is None`).
    """
    from django.conf import settings
    from django.urls import reverse
    from admissions.models import TraineeApplication
    from core.models import ApplicationTypeConfig
    from mailer.services import send_templated_email
    from notifications.models import Notification
    from partnerships.models import PartnershipProposal
    from volunteers.models import VolunteerApplication

    ApplicationTypeConfig.seed_defaults()
    configs = {c.type_key: c for c in ApplicationTypeConfig.objects.all()}
    now = timezone.now()
    base_url = getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000').rstrip('/')

    staff_reminders = 0
    applicant_reminders = 0
    expired_invitations = 0

    models_and_dates = [
        (TraineeApplication, 'applied_at', [TraineeApplication.STATUS_PENDING, TraineeApplication.STATUS_UNDER_REVIEW]),
        (VolunteerApplication, 'created_at', [VolunteerApplication.STATUS_PENDING, VolunteerApplication.STATUS_UNDER_REVIEW]),
        (PartnershipProposal, 'submitted_at', [PartnershipProposal.STATUS_NEW, PartnershipProposal.STATUS_REVIEW]),
    ]

    for model_cls, date_field, pending_statuses in models_and_dates:
        for rec in model_cls.objects.filter(is_deleted=False):
            t_key = getattr(rec, 'application_type_key', 'volunteer')
            cfg = configs.get(t_key)
            pending_days = cfg.reminder_pending_days if cfg else 3
            incomplete_days = cfg.reminder_incomplete_days if cfg else 2

            # 1. Expire stale invitations
            if rec.invitation_token and not rec.invitation_used_at and rec.invitation_expires_at and rec.invitation_expires_at < now:
                if rec.invitation_email_status != 'expired':
                    expired_invitations += 1
                    if not dry_run:
                        rec.invitation_email_status = 'expired'
                        rec.save(update_fields=['invitation_email_status'])

            # 2. Remind applicants with incomplete account setup
            elif (
                rec.invitation_token
                and not rec.invitation_used_at
                and not rec.user_id
                and rec.invitation_sent_at
                and rec.invitation_sent_at <= now - timedelta(days=incomplete_days)
                and (not rec.reminder_sent_at or rec.reminder_sent_at <= now - timedelta(days=incomplete_days))
            ):
                applicant_reminders += 1
                if not dry_run and getattr(rec, 'email', ''):
                    invite_url = f"{base_url}{reverse('accounts:volunteer_invite_signup', kwargs={'token': rec.invitation_token})}"
                    try:
                        send_templated_email(
                            template_key='incomplete_account_reminder',
                            recipient=rec.email,
                            context={
                                'name': getattr(rec, 'full_name', None) or getattr(rec, 'contact_person', 'Applicant'),
                                'reference_no': rec.reference_no,
                                'application_role': cfg.label if cfg else t_key.title(),
                                'invite_url': invite_url,
                            },
                            async_send=async_email,
                        )
                        rec.reminder_sent_at = now
                        rec.save(update_fields=['reminder_sent_at'])
                    except Exception:
                        pass

            # 3. Escalate pending applications older than reminder_pending_days to staff
            created_ts = getattr(rec, date_field, None)
            if (
                rec.status in pending_statuses
                and created_ts
                and created_ts <= now - timedelta(days=pending_days)
            ):
                staff_reminders += 1
                if not dry_run:
                    try:
                        Notification.objects.create(
                            is_broadcast=True,
                            target_role='admin',
                            title=f'SLA Escalation: {rec.reference_no} pending > {pending_days} days',
                            message=(
                                f'{cfg.label if cfg else t_key.title()} application {rec.reference_no} '
                                f'has been awaiting decision since {created_ts:%b %d, %Y}.'
                            ),
                            link_url=reverse('dashboard:application_center_detail', kwargs={'source_type': t_key, 'record_id': rec.pk}),
                            notification_type=Notification.TYPE_WARNING,
                        )
                    except Exception:
                        pass

    return {
        'staff_reminders': staff_reminders,
        'applicant_reminders': applicant_reminders,
        'expired_invitations': expired_invitations,
        'dry_run': dry_run,
    }

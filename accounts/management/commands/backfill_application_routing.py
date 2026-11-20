import os
import shutil
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile
from accounts.services import match_or_link_person, place_user, sync_cohort_seat_count
from admissions.models import Cohort, TraineeApplication
from core.models import ApplicationTypeConfig, AuditLog
from mailer.models import EmailTemplate
from notifications.models import ContactMessage
from partnerships.models import PartnerOrganization, PartnershipProposal
from volunteers.models import VolunteerApplication


class Command(BaseCommand):
    help = (
        'Backfill application intake routing, classification, person linking, PartnerOrganization promotion, '
        'and Needs Review detection (--dry-run by default; pass --apply to execute).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            default=False,
            help='Report planned routing, linking, classification, and Needs Review actions without modifying data (default).',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Back up the database and apply all routing, classification, person linking, and placement updates.',
        )

    def handle(self, *args, **options):
        apply_mode = bool(options.get('apply'))
        dry_run = not apply_mode

        mode_banner = 'APPLY MODE' if apply_mode else 'DRY-RUN MODE (no database changes)'
        self.stdout.write(self.style.MIGRATE_HEADING(f'=== Application Intake & Routing Backfill [{mode_banner}] ===\n'))

        if apply_mode:
            from django.conf import settings
            db_path = str(settings.DATABASES['default']['NAME'])
            if os.path.exists(db_path) and not db_path.startswith('file:memory'):
                ts = timezone.now().strftime('%Y%m%d_%H%M%S')
                scratch_dir = r'C:\Users\mash\.gemini\antigravity\brain\b1ed24fc-dcf8-47ce-93b7-1baa45b1a82b\scratch'
                if os.path.isdir(scratch_dir):
                    backup_path = os.path.join(scratch_dir, f'db_pre_routing_backfill_{ts}.sqlite3')
                else:
                    backup_path = f'{db_path}.pre_routing_{ts}.bak'
                shutil.copy2(db_path, backup_path)
                self.stdout.write(self.style.SUCCESS(f'Backed up database to: {backup_path}\n'))

        counts_by_type = {
            'student': 0,
            'volunteer': 0,
            'mentor': 0,
            'intern': 0,
            'partner': 0,
            'equipment': 0,
            'sponsor': 0,
            'enquiry': 0,
        }
        people_linked = 0
        classifications_updated = 0
        duplicates_merged = 0
        needs_review_count = 0
        partner_orgs_promoted = 0

        try:
            with transaction.atomic():
                ApplicationTypeConfig.seed_defaults()
                EmailTemplate.seed_default_templates()

                # 1. TraineeApplications
                self.stdout.write(self.style.HTTP_INFO('1. Inspecting TraineeApplication records:'))
                seen_open_students = {}
                for t in TraineeApplication.objects.select_related('program', 'cohort', 'user').filter(is_deleted=False).order_by('applied_at', 'id'):
                    counts_by_type['student'] += 1
                    matched_u = t.user or match_or_link_person(email=t.email, phone=t.phone_whatsapp)
                    actions = []
                    if matched_u and t.user_id != matched_u.id:
                        t.user = matched_u
                        if not t.email and matched_u.email:
                            t.email = matched_u.email
                        people_linked += 1
                        actions.append(f'link -> @{matched_u.username}')

                    person_key = (matched_u.id if matched_u else (t.email or t.phone_whatsapp).lower(), t.program_id, t.cohort_id)
                    if t.status in (TraineeApplication.STATUS_PENDING, TraineeApplication.STATUS_UNDER_REVIEW):
                        if person_key in seen_open_students:
                            primary_rec = seen_open_students[person_key]
                            t.reclassified_to = primary_rec.reference_no
                            t.soft_delete()
                            duplicates_merged += 1
                            actions.append(f'merged duplicate into {primary_rec.reference_no}')
                        else:
                            seen_open_students[person_key] = t

                    if not t.cohort_id and t.status == TraineeApplication.STATUS_PENDING:
                        t.needs_review = True
                        t.review_reason = 'No cohort assigned — needs cohort allocation.'
                        needs_review_count += 1
                        actions.append('flagged Needs Review (no cohort)')

                    if not t.status_timeline:
                        t.append_timeline(t.status, actor_name='Backfill', note='Backfilled initial status timeline.')
                        actions.append('seeded timeline')

                    t.save()
                    self.stdout.write(
                        f'  - [Student] {t.reference_no} | {t.full_name} ({t.email or t.phone_whatsapp}) | '
                        f'status={t.status} | actions={actions or ["already up-to-date"]}'
                    )

                # 2. VolunteerApplications (Volunteer / Mentor / Intern)
                self.stdout.write(self.style.HTTP_INFO('\n2. Inspecting VolunteerApplication records:'))
                seen_open_vols = {}
                for v in VolunteerApplication.objects.select_related('opportunity', 'user').filter(is_deleted=False).order_by('created_at', 'id'):
                    actions = []
                    matched_u = v.user or match_or_link_person(email=v.email, phone=v.phone)
                    if matched_u and v.user_id != matched_u.id:
                        v.user = matched_u
                        people_linked += 1
                        actions.append(f'link -> @{matched_u.username}')

                    if v.applicant_type == VolunteerApplication.TYPE_MENTOR and v.application_role != VolunteerApplication.ROLE_MENTOR:
                        v.application_role = VolunteerApplication.ROLE_MENTOR
                        classifications_updated += 1
                        actions.append('classified -> Mentor')
                    elif v.applicant_type == VolunteerApplication.TYPE_INTERN and v.application_role != VolunteerApplication.ROLE_INTERN:
                        v.application_role = VolunteerApplication.ROLE_INTERN
                        classifications_updated += 1
                        actions.append('classified -> Intern')

                    t_key = v.application_type_key
                    counts_by_type[t_key] += 1

                    person_key = (matched_u.id if matched_u else v.email.lower(), v.application_role, v.opportunity_id)
                    if v.status in (VolunteerApplication.STATUS_PENDING, VolunteerApplication.STATUS_UNDER_REVIEW):
                        if person_key in seen_open_vols:
                            primary_rec = seen_open_vols[person_key]
                            v.reclassified_to = primary_rec.reference_no
                            v.soft_delete()
                            duplicates_merged += 1
                            actions.append(f'merged duplicate into {primary_rec.reference_no}')
                        else:
                            seen_open_vols[person_key] = v

                    if not v.status_timeline:
                        v.append_timeline(v.status, actor_name='Backfill', note=f'Backfilled {t_key} application timeline.')
                        actions.append('seeded timeline')

                    v.save()
                    self.stdout.write(
                        f'  - [{t_key.title()}] {v.reference_no} | {v.full_name} ({v.email}) | '
                        f'status={v.status} | actions={actions or ["already up-to-date"]}'
                    )

                # 3. PartnershipProposals (Partner / Equipment / Sponsor)
                self.stdout.write(self.style.HTTP_INFO('\n3. Inspecting PartnershipProposal records:'))
                for p in PartnershipProposal.objects.select_related('user', 'partner_organization').filter(is_deleted=False).order_by('submitted_at', 'id'):
                    actions = []
                    matched_u = p.user or match_or_link_person(email=p.email, phone=p.phone)
                    if matched_u and p.user_id != matched_u.id:
                        p.user = matched_u
                        people_linked += 1
                        actions.append(f'link -> @{matched_u.username}')

                    cat_key, needs_rev, rev_reason = PartnershipProposal.classify_proposal_category(
                        p.support_type, p.org_type, p.proposal_details
                    )
                    if p.proposal_category != cat_key:
                        p.proposal_category = cat_key
                        classifications_updated += 1
                        actions.append(f'classified -> {cat_key}')
                    counts_by_type[cat_key] += 1

                    if needs_rev and not p.needs_review:
                        p.needs_review = True
                        p.review_reason = rev_reason
                        needs_review_count += 1
                        actions.append(f'flagged Needs Review ({rev_reason})')

                    if p.status in (
                        PartnershipProposal.STATUS_ACCEPTED,
                        PartnershipProposal.STATUS_ONBOARDED,
                        PartnershipProposal.STATUS_COMPLETED,
                    ) and not p.partner_organization_id:
                        tier_map = {
                            PartnershipProposal.CATEGORY_EQUIPMENT: PartnerOrganization.TIER_TECH,
                            PartnershipProposal.CATEGORY_SPONSOR: PartnerOrganization.TIER_ANCHOR,
                            PartnershipProposal.CATEGORY_PARTNER: PartnerOrganization.TIER_COMMUNITY,
                        }
                        p_org = PartnerOrganization.objects.filter(name__iexact=p.organization_name).first()
                        if not p_org:
                            p_org = PartnerOrganization.objects.create(
                                name=p.organization_name,
                                tier=tier_map.get(cat_key, PartnerOrganization.TIER_COMMUNITY),
                                website_url=p.website or '',
                                description=p.proposal_details[:600],
                                is_active=True,
                            )
                            partner_orgs_promoted += 1
                            actions.append(f'promoted PartnerOrganization "{p_org.name}"')
                        p.partner_organization = p_org

                    if not p.status_timeline:
                        p.append_timeline(p.status, actor_name='Backfill', note=f'Backfilled {cat_key} proposal timeline.')
                        actions.append('seeded timeline')

                    p.save()
                    self.stdout.write(
                        f'  - [{cat_key.title()}] {p.reference_no} | {p.organization_name} ({p.contact_person} <{p.email}>) | '
                        f'status={p.status} | actions={actions or ["already up-to-date"]}'
                    )

                # 4. ContactMessages (General Enquiries & Application-Intent Detection -> Needs Review)
                self.stdout.write(self.style.HTTP_INFO('\n4. Inspecting ContactMessage records:'))
                for cm in ContactMessage.objects.select_related('user').filter(is_deleted=False).order_by('created_at', 'id'):
                    counts_by_type['enquiry'] += 1
                    actions = []
                    if not cm.reference_no:
                        actions.append('assigned ENQ reference_no')
                    matched_u = cm.user or match_or_link_person(email=cm.email, phone=cm.phone)
                    if matched_u and cm.user_id != matched_u.id:
                        cm.user = matched_u
                        people_linked += 1
                        actions.append(f'link -> @{matched_u.username}')

                    needs_rev, detected_t, rev_reason = ContactMessage.detect_application_intent(cm.subject, cm.message)
                    if needs_rev and cm.status != ContactMessage.STATUS_RECLASSIFIED:
                        if not cm.needs_review or cm.detected_type != detected_t:
                            cm.needs_review = True
                            cm.detected_type = detected_t
                            cm.review_reason = rev_reason
                            actions.append(f'flagged Needs Review (detected={detected_t})')
                        needs_review_count += 1

                    if not cm.status_timeline:
                        cm.append_timeline(cm.status, actor_name='Backfill', note='Backfilled enquiry timeline.')
                        actions.append('seeded timeline')

                    cm.save()
                    self.stdout.write(
                        f'  - [Enquiry] {cm.reference_no} | {cm.name} <{cm.email}> | subject={cm.subject!r} | '
                        f'needs_review={cm.needs_review} | actions={actions or ["already up-to-date"]}'
                    )

                # 5. Sync Approved Users & Cohort Seats
                self.stdout.write(self.style.HTTP_INFO('\n5. Syncing Approved User Placements & Cohort Seats:'))
                for u in User.objects.select_related('profile').order_by('id'):
                    prof = getattr(u, 'profile', None)
                    if prof and not prof.is_deleted and (prof.status == Profile.STATUS_APPROVED or u.is_superuser or u.is_staff):
                        if not (u.is_superuser or u.is_staff) or prof.user_type:
                            res = place_user(u, send_notifications=False)
                            self.stdout.write(
                                f'  - User #{u.id} @{u.username} -> primary={res["primary_type"]} active={res["active_types"]}'
                            )

                for c in Cohort.objects.all():
                    sync_cohort_seat_count(c)

                summary_line = (
                    f'Summary: Types={counts_by_type} | PeopleLinked={people_linked} | '
                    f'ClassificationsUpdated={classifications_updated} | PartnerOrgsPromoted={partner_orgs_promoted} | '
                    f'DuplicatesMerged={duplicates_merged} | SentToNeedsReview={needs_review_count}'
                )

                if dry_run:
                    raise RuntimeError('DRY_RUN_ROLLBACK')

                AuditLog.log(
                    'BACKFILL_APPLICATION_ROUTING_APPLIED',
                    actor=None,
                    target_model='ApplicationsCenter',
                    target_id='all',
                    details=summary_line,
                )
        except RuntimeError as exc:
            if str(exc) != 'DRY_RUN_ROLLBACK':
                raise

        self.stdout.write('')
        if dry_run:
            self.stdout.write(self.style.WARNING(f'[DRY-RUN] {summary_line}\nNo data was modified. Run with --apply to execute.'))
        else:
            self.stdout.write(self.style.SUCCESS(f'[APPLIED] {summary_line}'))

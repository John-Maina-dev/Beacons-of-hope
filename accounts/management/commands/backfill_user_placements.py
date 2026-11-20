import shutil
from pathlib import Path
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile
from accounts.services import infer_user_types, place_user, sync_cohort_seat_count
from admissions.models import Cohort, TraineeApplication
from volunteers.models import VolunteerApplication


class Command(BaseCommand):
    help = (
        'Backfill smart user placements for existing approved users and applications. '
        'Defaults to --dry-run (read-only preview). Pass --apply to execute inside an atomic transaction after backing up the database.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            default=False,
            help='Show which users would be placed in which list without modifying data (default behavior unless --apply is passed).',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Back up the database and apply placements idempotently inside a transaction.',
        )

    def handle(self, *args, **options):
        apply_changes = bool(options.get('apply'))
        mode_label = 'APPLY MODE' if apply_changes else 'DRY-RUN MODE (no database changes)'
        self.stdout.write(self.style.MIGRATE_HEADING(f'=== Smart User Placement Backfill [{mode_label}] ==='))

        users = list(User.objects.select_related('profile').order_by('id'))
        summary = {
            'total_users': len(users),
            'approved_users': 0,
            'student': 0,
            'volunteer': 0,
            'mentor': 0,
            'donor': 0,
            'partner': 0,
            'unassigned': 0,
            'records_created': 0,
            'records_linked': 0,
        }

        plan_rows = []
        for u in users:
            prof = getattr(u, 'profile', None)
            status = prof.status if prof else (Profile.STATUS_APPROVED if (u.is_superuser or u.is_staff) else Profile.STATUS_PENDING)
            if status != Profile.STATUS_APPROVED and not (u.is_superuser or u.is_staff):
                continue
            summary['approved_users'] += 1
            primary_type, active_types = infer_user_types(u)
            for t in active_types:
                if t in summary:
                    summary[t] += 1
            if not active_types and not (u.is_superuser or u.is_staff):
                summary['unassigned'] += 1

            plan_rows.append((u, status, primary_type, sorted(active_types)))

        self.stdout.write('\nPlanned Placements for Approved Users:')
        for u, st, primary, active in plan_rows:
            active_str = ', '.join(active) if active else ('admin_only' if (u.is_superuser or u.is_staff) else 'UNASSIGNED (Needs Admin Classification)')
            self.stdout.write(
                f'  - User #{u.id} @{u.username} ({u.email or "no-email"}) | '
                f'status={st} | primary={primary or "unassigned"} | lists=[{active_str}]'
            )

        if not apply_changes:
            self.stdout.write(
                self.style.WARNING(
                    f'\nDry-run summary: {summary["approved_users"]} approved user(s) inspected -> '
                    f'Students={summary["student"]}, Volunteers={summary["volunteer"]}, Mentors={summary["mentor"]}, '
                    f'Donors={summary["donor"]}, Partners={summary["partner"]}, Unassigned={summary["unassigned"]}. '
                    'No data was modified. Run with --apply to execute.'
                )
            )
            return

        # Back up SQLite database before applying
        db_name = settings.DATABASES['default'].get('NAME')
        if db_name and Path(db_name).exists() and str(db_name).endswith('.sqlite3'):
            ts = timezone.now().strftime('%Y%m%d_%H%M%S')
            backup_path = Path(db_name).with_name(f'db_pre_backfill_{ts}.sqlite3')
            shutil.copy2(db_name, backup_path)
            self.stdout.write(self.style.SUCCESS(f'Backed up database to: {backup_path}'))

        with transaction.atomic():
            for u, st, primary, active in plan_rows:
                res = place_user(u, actor=None, send_notifications=False)
                summary['records_created'] += len(res.get('created_records', []))
                summary['records_linked'] += len(res.get('linked_records', []))

            for cohort in Cohort.objects.all():
                sync_cohort_seat_count(cohort)

        self.stdout.write(
            self.style.SUCCESS(
                f'\nApplied smart placements for {summary["approved_users"]} approved user(s): '
                f'Students={summary["student"]}, Volunteers={summary["volunteer"]}, Mentors={summary["mentor"]}, '
                f'Donors={summary["donor"]}, Partners={summary["partner"]}, Unassigned={summary["unassigned"]} | '
                f'Created={summary["records_created"]} new list record(s), Linked={summary["records_linked"]} existing record(s).'
            )
        )

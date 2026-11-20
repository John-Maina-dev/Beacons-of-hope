import os
import shutil
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile
from core.models import AuditLog


class Command(BaseCommand):
    help = (
        'Create missing Profile records for any existing auth_user rows without deleting or changing existing data '
        '(--dry-run by default; pass --apply to execute).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            default=False,
            help='Report users missing a Profile without modifying the database (default).',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Back up the database and create missing Profile rows in a transaction.',
        )

    def handle(self, *args, **options):
        apply_mode = bool(options.get('apply'))
        dry_run = not apply_mode
        mode_banner = 'APPLY MODE' if apply_mode else 'DRY-RUN MODE (no database changes)'
        self.stdout.write(self.style.MIGRATE_HEADING(f'=== Missing Profile Backfill [{mode_banner}] ===\n'))

        total_users = User.objects.count()
        missing_qs = User.objects.filter(profile__isnull=True).order_by('id')
        missing_users = list(missing_qs)

        self.stdout.write(f'Total auth_user records: {total_users}')
        self.stdout.write(f'Users missing a Profile: {len(missing_users)}')

        for u in missing_users:
            role = (
                Profile.ROLE_SUPER_ADMIN
                if u.is_superuser
                else (Profile.ROLE_ADMIN if u.is_staff else Profile.ROLE_USER)
            )
            status = Profile.STATUS_APPROVED if (u.is_superuser or u.is_staff) else Profile.STATUS_PENDING
            u_type = Profile.TYPE_SUPPORTER if role == Profile.ROLE_USER else Profile.TYPE_UNASSIGNED
            self.stdout.write(
                f'  - Would create Profile for User #{u.id} @{u.username} ({u.email}) -> '
                f'role={role}, status={status}, user_type={u_type or "admin"}'
            )

        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    f'\n[DRY-RUN] Summary: inspected={total_users}, missing_profiles={len(missing_users)}. '
                    'No data was modified. Run with --apply to create missing profiles.'
                )
            )
            return

        from django.conf import settings
        db_path = str(settings.DATABASES['default']['NAME'])
        if os.path.exists(db_path) and not db_path.startswith('file:memory'):
            ts = timezone.now().strftime('%Y%m%d_%H%M%S')
            scratch_dir = r'C:\Users\mash\.gemini\antigravity\brain\b1ed24fc-dcf8-47ce-93b7-1baa45b1a82b\scratch'
            if os.path.isdir(scratch_dir):
                backup_path = os.path.join(scratch_dir, f'db_pre_profile_backfill_{ts}.sqlite3')
            else:
                backup_path = f'{db_path}.pre_profile_{ts}.bak'
            shutil.copy2(db_path, backup_path)
            self.stdout.write(self.style.SUCCESS(f'Backed up database to: {backup_path}'))

        created_count = 0
        with transaction.atomic():
            for u in missing_users:
                role = (
                    Profile.ROLE_SUPER_ADMIN
                    if u.is_superuser
                    else (Profile.ROLE_ADMIN if u.is_staff else Profile.ROLE_USER)
                )
                status = Profile.STATUS_APPROVED if (u.is_superuser or u.is_staff) else Profile.STATUS_PENDING
                u_type = Profile.TYPE_SUPPORTER if role == Profile.ROLE_USER else Profile.TYPE_UNASSIGNED
                prof, created = Profile.objects.get_or_create(
                    user=u,
                    defaults={
                        'role': role,
                        'status': status,
                        'user_type': u_type,
                        'email_verified': bool(u.is_superuser or u.is_staff),
                        'email_verified_at': timezone.now() if (u.is_superuser or u.is_staff) else None,
                    },
                )
                if created:
                    prof.sync_role_and_groups(save_user=False)
                    created_count += 1

            if created_count:
                AuditLog.log(
                    'BACKFILL_MISSING_PROFILES_APPLIED',
                    actor=None,
                    target_model='Profile',
                    target_id=str(created_count),
                    details=f'Created {created_count} missing Profile record(s) out of {total_users} total users.',
                )

        self.stdout.write(
            self.style.SUCCESS(
                f'\n[APPLIED] Created {created_count} missing Profile(s) out of {total_users} total users.'
            )
        )

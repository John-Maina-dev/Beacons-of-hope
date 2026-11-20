import os
import shutil
import subprocess
import tarfile
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = 'Creates an encrypted-safe timestamped database backup (PostgreSQL pg_dump or SQLite + JSON) and media tarball archive.'

    def add_arguments(self, parser):
        parser.add_argument('--output-dir', type=str, default=str(Path(settings.BASE_DIR) / 'backups'), help='Target directory for backup archives')
        parser.add_argument('--retention-days', type=int, default=14, help='Delete backup artifacts older than N days (0 disables pruning)')
        parser.add_argument('--skip-media', action='store_true', help='Skip creating the media/ .tar.gz archive')

    def handle(self, *args, **options):
        out_dir = Path(options['output_dir'])
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = timezone.now().strftime('%Y%m%d_%H%M%S')

        # 1. Native Database Dump (PostgreSQL pg_dump or SQLite file copy)
        db_cfg = settings.DATABASES['default']
        engine = db_cfg.get('ENGINE', '')
        db_name = str(db_cfg.get('NAME', ''))

        if 'postgresql' in engine:
            pg_dump_file = out_dir / f'bohn_postgres_{stamp}.sql'
            env = os.environ.copy()
            if db_cfg.get('PASSWORD'):
                env['PGPASSWORD'] = db_cfg['PASSWORD']
            cmd = ['pg_dump', '--no-owner', '--no-privileges', '-f', str(pg_dump_file)]
            if db_cfg.get('HOST'):
                cmd.extend(['-h', str(db_cfg['HOST'])])
            if db_cfg.get('PORT'):
                cmd.extend(['-p', str(db_cfg['PORT'])])
            if db_cfg.get('USER'):
                cmd.extend(['-U', str(db_cfg['USER'])])
            cmd.append(db_name)
            try:
                subprocess.run(cmd, env=env, check=True, capture_output=True, text=True)
                self.stdout.write(self.style.SUCCESS(f'PostgreSQL dump saved: {pg_dump_file}'))
            except (FileNotFoundError, subprocess.CalledProcessError) as exc:
                self.stderr.write(self.style.WARNING(f'pg_dump failed or unavailable ({exc}); continuing with JSON dumpdata.'))
        elif db_name and os.path.isfile(db_name):
            sqlite_out = out_dir / f'bohn_sqlite_{stamp}.sqlite3'
            shutil.copy2(db_name, sqlite_out)
            self.stdout.write(self.style.SUCCESS(f'SQLite backup saved: {sqlite_out}'))

        # 2. Portable Django JSON Snapshot
        json_out = out_dir / f'bohn_snapshot_{stamp}.json'
        with open(json_out, 'w', encoding='utf-8') as f:
            call_command(
                'dumpdata',
                '--natural-foreign',
                '--natural-primary',
                '--indent=2',
                exclude=['contenttypes', 'auth.permission', 'sessions.session'],
                stdout=f,
            )
        self.stdout.write(self.style.SUCCESS(f'JSON snapshot saved: {json_out}'))

        # 3. Media Archive (.tar.gz)
        if not options['skip_media'] and os.path.isdir(settings.MEDIA_ROOT):
            media_tar = out_dir / f'bohn_media_{stamp}.tar.gz'
            with tarfile.open(media_tar, 'w:gz') as tar:
                tar.add(settings.MEDIA_ROOT, arcname='media')
            self.stdout.write(self.style.SUCCESS(f'Media archive saved: {media_tar}'))

        # 4. Retention Pruning
        keep_days = int(options['retention_days'] or 0)
        if keep_days > 0:
            cutoff = timezone.now() - timedelta(days=keep_days)
            removed = 0
            for item in out_dir.iterdir():
                if item.is_file() and item.name.startswith('bohn_'):
                    mtime = timezone.datetime.fromtimestamp(item.stat().st_mtime, tz=timezone.get_current_timezone())
                    if mtime < cutoff:
                        item.unlink()
                        removed += 1
            if removed:
                self.stdout.write(f'Pruned {removed} backup file(s) older than {keep_days} days.')

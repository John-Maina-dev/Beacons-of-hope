import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from admissions.models import Cohort
from core.models import ContentPage, FAQ, NewsEvent, Story, Testimonial
from core.sanitizer import sanitize_rich_text
from donations.models import TransparencyDocument
from programs.models import Program
from volunteers.models import VolunteerOpportunity


class Command(BaseCommand):
    help = (
        'Scan and clean rich-text fields across Stories, Pages, News, Programs, Testimonials, '
        'FAQs, and Volunteer Opportunities so no raw <p> or <strong> tags appear on public pages.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--preview',
            '--dry-run',
            action='store_true',
            dest='preview',
            help='Preview which records would be cleaned without modifying the database.',
        )

    def handle(self, *args, **options):
        preview = options['preview']
        targets = [
            (Story, ['content', 'before_situation', 'after_outcome']),
            (ContentPage, ['content']),
            (NewsEvent, ['content']),
            (Program, ['summary', 'description', 'curriculum_overview']),
            (VolunteerOpportunity, ['description', 'requirements']),
            (Testimonial, ['quote']),
            (FAQ, ['answer']),
            (TransparencyDocument, ['summary', 'description']),
            (Cohort, ['notes']),
        ]

        backup_records = []
        updated_count = 0

        for model_cls, field_names in targets:
            model_label = f'{model_cls._meta.app_label}.{model_cls.__name__}'
            for obj in model_cls.objects.all():
                changed_fields = {}
                original_fields = {}
                for fname in field_names:
                    if not hasattr(obj, fname):
                        continue
                    raw_val = getattr(obj, fname) or ''
                    if not raw_val.strip():
                        continue
                    cleaned_val = sanitize_rich_text(raw_val)
                    if cleaned_val != raw_val:
                        original_fields[fname] = raw_val
                        changed_fields[fname] = cleaned_val

                if changed_fields:
                    updated_count += 1
                    backup_records.append(
                        {
                            'model': model_label,
                            'pk': obj.pk,
                            'str': str(obj),
                            'original': original_fields,
                            'cleaned': changed_fields,
                        }
                    )
                    if preview:
                        self.stdout.write(
                            f'[PREVIEW] Would clean {model_label} #{obj.pk} ({obj}) — fields: {", ".join(changed_fields.keys())}'
                        )

        if preview:
            self.stdout.write(
                self.style.SUCCESS(f'Preview complete: {updated_count} record(s) would be cleaned.')
            )
            return

        if backup_records:
            backup_dir = Path(settings.BASE_DIR) / 'backups'
            backup_dir.mkdir(parents=True, exist_ok=True)
            ts = timezone.now().strftime('%Y%m%d_%H%M%S')
            backup_file = backup_dir / f'rich_text_backup_{ts}.json'
            backup_file.write_text(json.dumps(backup_records, indent=2, ensure_ascii=False), encoding='utf-8')
            self.stdout.write(f'Backed up {len(backup_records)} record(s) to {backup_file}')

            for model_cls, field_names in targets:
                for obj in model_cls.objects.all():
                    dirty = []
                    for fname in field_names:
                        if not hasattr(obj, fname):
                            continue
                        raw_val = getattr(obj, fname) or ''
                        if not raw_val.strip():
                            continue
                        cleaned_val = sanitize_rich_text(raw_val)
                        if cleaned_val != raw_val:
                            setattr(obj, fname, cleaned_val)
                            dirty.append(fname)
                    if dirty:
                        obj.save(update_fields=dirty)

        self.stdout.write(
            self.style.SUCCESS(f'Rich-text cleanup complete: {updated_count} record(s) sanitized.')
        )

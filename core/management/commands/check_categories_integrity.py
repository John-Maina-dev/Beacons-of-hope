"""
Read-only management command to verify data integrity of Categories & Typed Values across all 9 scopes.
Safe to run anytime in production (executes SELECT queries only; makes zero database modifications).
"""
import json
from collections import defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from core.models import Category, Story, StorySubmission, TypedOption
from core.taxonomy import (
    SCOPE_MODEL_REFS,
    SCOPE_STORY_CATEGORY,
    get_bulk_usage_breakdowns,
    get_option_usage_breakdown,
)


def run_categories_integrity_audit() -> dict:
    """Execute a 100% read-only audit of TypedOption integrity across all 9 scopes."""
    all_opts = list(TypedOption.objects.all().order_by('scope', 'display_order', 'name'))
    active_opts = [o for o in all_opts if not o.is_deleted]

    # 1. Duplicate (scope, slug) and duplicate case-insensitive (scope, name)
    dup_slugs = list(
        TypedOption.objects.values('scope', 'slug').annotate(c=Count('id')).filter(c__gt=1)
    )
    ci_map = defaultdict(list)
    for o in all_opts:
        ci_map[(o.scope, o.name.strip().lower())].append({
            'id': o.id, 'name': o.name, 'is_active': o.is_active, 'is_deleted': o.is_deleted,
        })
    dup_ci_names = [
        {'scope': sc, 'lower_name': low, 'rows': rows}
        for (sc, low), rows in ci_map.items()
        if len(rows) > 1
    ]

    # 2. Verify bulk usage counts match direct per-option DB counts
    bulk_map = get_bulk_usage_breakdowns(active_opts)
    wrong_counts = []
    unused_disabled = []
    for opt in active_opts:
        direct = get_option_usage_breakdown(opt)
        bulk = bulk_map.get(opt.pk, {'total': 0, 'breakdown': []})
        if direct['total'] != bulk['total'] or direct['breakdown'] != bulk['breakdown']:
            wrong_counts.append({
                'option_id': opt.pk,
                'scope': opt.scope,
                'name': opt.name,
                'direct': direct,
                'bulk': bulk,
            })
        if not opt.is_active and direct['total'] == 0:
            unused_disabled.append({
                'option_id': opt.pk,
                'scope': opt.scope,
                'name': opt.name,
                'slug': opt.slug,
            })

    # 3. Check orphans, deleted references, and NULL/blank required values across all 9 scopes
    orphans = []
    pointing_deleted = []
    null_or_blank_required = []

    # Story categories FK parity (core.Category <-> TypedOption story_category)
    story_active_names = {o.name.strip().lower() for o in all_opts if o.scope == SCOPE_STORY_CATEGORY and not o.is_deleted}
    story_deleted_names = {o.name.strip().lower() for o in all_opts if o.scope == SCOPE_STORY_CATEGORY and o.is_deleted}
    for cat in Category.objects.all():
        low = cat.name.strip().lower()
        if low in story_deleted_names and low not in story_active_names:
            pointing_deleted.append({
                'scope': SCOPE_STORY_CATEGORY,
                'model': 'core.Category',
                'value': cat.name,
                'count': cat.stories.count() + cat.submissions.count(),
            })
        elif low not in story_active_names:
            orphans.append({
                'scope': SCOPE_STORY_CATEGORY,
                'model': 'core.Category',
                'value': cat.name,
                'count': cat.stories.count() + cat.submissions.count(),
            })

    # Text-field scopes
    for sc, refs in SCOPE_MODEL_REFS.items():
        active_names = {o.name.strip().lower() for o in all_opts if o.scope == sc and not o.is_deleted}
        active_legacy = {o.legacy_code.strip().lower() for o in all_opts if o.scope == sc and not o.is_deleted and o.legacy_code}
        deleted_names = {o.name.strip().lower() for o in all_opts if o.scope == sc and o.is_deleted}
        deleted_legacy = {o.legacy_code.strip().lower() for o in all_opts if o.scope == sc and o.is_deleted and o.legacy_code}

        for app_label, model_name, field_name in refs:
            model_cls = apps.get_model(app_label, model_name)
            field_obj = model_cls._meta.get_field(field_name)
            nb_count = model_cls.objects.filter(
                Q(**{f'{field_name}__isnull': True}) | Q(**{field_name: ''})
            ).count()
            if nb_count > 0 and not getattr(field_obj, 'blank', False):
                null_or_blank_required.append({
                    'scope': sc,
                    'model': f'{app_label}.{model_name}.{field_name}',
                    'count': nb_count,
                })

            for row in model_cls.objects.exclude(**{field_name: ''}).values(field_name).annotate(c=Count('id')):
                val = (row[field_name] or '').strip()
                if not val:
                    continue
                vl = val.lower()
                if vl in active_names or vl in active_legacy:
                    continue
                if vl in deleted_names or vl in deleted_legacy:
                    pointing_deleted.append({
                        'scope': sc,
                        'model': f'{app_label}.{model_name}.{field_name}',
                        'value': val,
                        'count': row['c'],
                    })
                else:
                    orphans.append({
                        'scope': sc,
                        'model': f'{app_label}.{model_name}.{field_name}',
                        'value': val,
                        'count': row['c'],
                    })

    # 4. Also check deleted TypedOptions still referenced by records
    deleted_in_use = []
    for opt in all_opts:
        if opt.is_deleted:
            u = get_option_usage_breakdown(opt)
            if u['total'] > 0:
                deleted_in_use.append({
                    'option_id': opt.pk,
                    'scope': opt.scope,
                    'name': opt.name,
                    'usage_total': u['total'],
                })

    error_count = (
        len(dup_slugs)
        + len(dup_ci_names)
        + len(wrong_counts)
        + len(orphans)
        + len(pointing_deleted)
        + len(null_or_blank_required)
        + len(deleted_in_use)
    )
    return {
        'summary': {
            'total_options': len(all_opts),
            'active_options': sum(1 for o in all_opts if not o.is_deleted and o.is_active),
            'disabled_options': sum(1 for o in all_opts if not o.is_deleted and not o.is_active),
            'deleted_options': sum(1 for o in all_opts if o.is_deleted),
            'errors': error_count,
            'warnings': len(unused_disabled),
            'status': 'OK' if error_count == 0 else 'ISSUES_FOUND',
        },
        'duplicate_slugs': dup_slugs,
        'duplicate_case_insensitive_names': dup_ci_names,
        'wrong_counts': wrong_counts,
        'orphans': orphans,
        'pointing_to_deleted': pointing_deleted,
        'deleted_still_in_use': deleted_in_use,
        'null_or_blank_required': null_or_blank_required,
        'unused_disabled': unused_disabled,
    }


class Command(BaseCommand):
    help = (
        'Read-only integrity audit for Categories & Typed Values across all 9 scopes. '
        'Reports orphans, duplicate slugs/names, wrong usage counts, deleted-in-use rows, and unused disabled values.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--json',
            action='store_true',
            dest='as_json',
            help='Output the integrity report as JSON.',
        )
        parser.add_argument(
            '--strict',
            action='store_true',
            help='Exit with non-zero status code if any integrity errors are detected.',
        )

    def handle(self, *args, **options):
        report = run_categories_integrity_audit()

        if options.get('as_json'):
            self.stdout.write(json.dumps(report, indent=2, default=str))
        else:
            s = report['summary']
            self.stdout.write('=== Categories & Typed Values Integrity Report (Read-Only) ===')
            self.stdout.write(
                f"Options: total={s['total_options']} | active={s['active_options']} | "
                f"disabled={s['disabled_options']} | in_trash={s['deleted_options']}"
            )
            self.stdout.write(f"Duplicate slugs:                  {len(report['duplicate_slugs'])}")
            self.stdout.write(f"Duplicate case-insensitive names: {len(report['duplicate_case_insensitive_names'])}")
            self.stdout.write(f"Wrong usage counts:               {len(report['wrong_counts'])}")
            self.stdout.write(f"Orphan / unregistered values:     {len(report['orphans'])}")
            self.stdout.write(f"Records pointing to Trash items:  {len(report['pointing_to_deleted'])}")
            self.stdout.write(f"Trashed items still in use:       {len(report['deleted_still_in_use'])}")
            self.stdout.write(f"NULL/blank required values:       {len(report['null_or_blank_required'])}")
            self.stdout.write(f"Unused disabled values (info):    {len(report['unused_disabled'])}")

            for key in (
                'duplicate_slugs',
                'duplicate_case_insensitive_names',
                'wrong_counts',
                'orphans',
                'pointing_to_deleted',
                'deleted_still_in_use',
                'null_or_blank_required',
                'unused_disabled',
            ):
                if report[key]:
                    self.stdout.write(f'\n[{key}]')
                    for item in report[key]:
                        self.stdout.write(f'  - {item}')

            if s['errors'] == 0:
                self.stdout.write(self.style.SUCCESS('\nINTEGRITY CHECK PASSED: 0 errors found.'))
            else:
                self.stdout.write(self.style.ERROR(f"\nINTEGRITY CHECK FAILED: {s['errors']} error(s) found."))

        if options.get('strict') and report['summary']['errors'] > 0:
            raise SystemExit(1)

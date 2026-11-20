import re
from django.apps import apps
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.text import slugify

try:
    import bleach
except ImportError:
    bleach = None

from core.models import AuditLog, TypedOption

SCOPE_PROGRAM_TRACK = TypedOption.SCOPE_PROGRAM_TRACK
SCOPE_OPPORTUNITY_CATEGORY = TypedOption.SCOPE_OPPORTUNITY_CATEGORY
SCOPE_PARTNERSHIP_SUPPORT = TypedOption.SCOPE_PARTNERSHIP_SUPPORT
SCOPE_STORY_CATEGORY = TypedOption.SCOPE_STORY_CATEGORY
SCOPE_NEWS_CATEGORY = TypedOption.SCOPE_NEWS_CATEGORY
SCOPE_FAQ_CATEGORY = TypedOption.SCOPE_FAQ_CATEGORY
SCOPE_DOCUMENT_CATEGORY = TypedOption.SCOPE_DOCUMENT_CATEGORY
SCOPE_PARTNER_TIER = TypedOption.SCOPE_PARTNER_TIER
SCOPE_GALLERY_CATEGORY = TypedOption.SCOPE_GALLERY_CATEGORY

KNOWN_ACRONYMS = {
    'ict': 'ICT',
    'ai': 'AI',
    'it': 'IT',
    'iot': 'IoT',
    'stem': 'STEM',
    'tvet': 'TVET',
    'ngo': 'NGO',
    'cbo': 'CBO',
    'wash': 'WASH',
    'hr': 'HR',
    'sms': 'SMS',
    'ui': 'UI',
    'ux': 'UX',
    'ui/ux': 'UI/UX',
    'pr': 'PR',
    'm&e': 'M&E',
    'r&d': 'R&D',
    'csr': 'CSR',
    'mou': 'MoU',
}

SMALL_CONNECTORS = {'and', 'of', 'in', 'for', 'to', 'on', 'with', 'or', 'the', 'a', 'an', 'by', '&', '/'}

LEGACY_SCOPE_MAPS = {
    SCOPE_PROGRAM_TRACK: {
        'ict': 'Youth Digital Skills & Software Apprenticeship',
        'agriculture': 'Climate-Smart Agriculture & Hydroponics Incubator',
        'entrepreneurship': 'Agri-Business & Green Micro-Enterprise',
    },
    SCOPE_OPPORTUNITY_CATEGORY: {
        'agriculture': 'Climate-Smart Agriculture & Agroforestry',
        'ict': 'ICT, Coding & Technical Mentorship',
        'web_media': 'Digital Media, Video & Storytelling',
        'fundraising': 'Grant Writing & Resource Mobilization',
        'community': 'Community Welfare & Youth Empowerment',
    },
    SCOPE_PARTNERSHIP_SUPPORT: {
        'sponsor_project': 'Sponsor a Youth / Agriculture Cohort',
        'equipment': 'Donate Hardware (Laptops, Solar, Drip Kits)',
        'collaboration': 'Strategic Curriculum & Research Collaboration',
        'grant': 'Institutional Seed Grant / Project Funding',
    },
    SCOPE_NEWS_CATEGORY: {
        'news': 'News Chronicle',
        'event': 'Community Event',
        'announcement': 'Official Announcement',
    },
    SCOPE_DOCUMENT_CATEGORY: {
        'annual_report': 'Annual Activity Report',
        'audited_financials': 'Audited Financial Statement',
        'project_budget': 'Project Budget & Expenditure',
        'safeguarding': 'Safeguarding & Anti-Fraud Policy',
        'registration': 'NGO Registration Certificate',
    },
    SCOPE_PARTNER_TIER: {
        'anchor': 'Anchor Strategic Partner',
        'technology': 'Technology & Hardware Partner',
        'academic': 'Academic & Research Partner',
        'community': 'County & Grassroots Cooperative',
    },
    SCOPE_GALLERY_CATEGORY: {
        'community_chronicles': 'Community Chronicles',
    },
}

# Maps each text-based taxonomy scope to all linked (app_label, model_name, field_name) targets.
# SCOPE_STORY_CATEGORY is handled separately via the core.Category FK.
SCOPE_MODEL_REFS = {
    SCOPE_PROGRAM_TRACK: [
        ('programs', 'Program', 'track'),
    ],
    SCOPE_OPPORTUNITY_CATEGORY: [
        ('volunteers', 'VolunteerOpportunity', 'category'),
        ('volunteers', 'VolunteerApplication', 'area_of_interest'),
    ],
    SCOPE_PARTNERSHIP_SUPPORT: [
        ('partnerships', 'PartnershipProposal', 'support_type'),
    ],
    SCOPE_NEWS_CATEGORY: [
        ('core', 'NewsEvent', 'category'),
    ],
    SCOPE_FAQ_CATEGORY: [
        ('core', 'FAQ', 'category'),
    ],
    SCOPE_DOCUMENT_CATEGORY: [
        ('donations', 'TransparencyDocument', 'doc_type'),
    ],
    SCOPE_PARTNER_TIER: [
        ('partnerships', 'PartnerOrganization', 'tier'),
    ],
    SCOPE_GALLERY_CATEGORY: [
        ('gallery', 'Album', 'category'),
    ],
}

_HTML_OR_SCRIPT_RE = re.compile(r'<[^>]*>|[<>]|javascript:|vbscript:|on\w+\s*=', re.IGNORECASE)


def _capitalize_word(word: str, *, is_first: bool, force_title: bool) -> str:
    if not word:
        return word
    low = word.lower()
    if low in KNOWN_ACRONYMS:
        return KNOWN_ACRONYMS[low]
    if '-' in word and word != '-':
        parts = word.split('-')
        return '-'.join(
            _capitalize_word(p, is_first=(is_first and idx == 0), force_title=force_title)
            for idx, p in enumerate(parts)
        )
    if '/' in word and word != '/':
        parts = word.split('/')
        return '/'.join(
            _capitalize_word(p, is_first=(is_first and idx == 0), force_title=force_title)
            for idx, p in enumerate(parts)
        )
    if not is_first and low in SMALL_CONNECTORS:
        return low
    if force_title or word.islower() or word.isupper():
        return word.capitalize()
    return word


def smart_capitalize_typed_text(text: str) -> str:
    """
    Apply consistent capitalization while respecting acronyms (ICT, STEM, IoT)
    and intentional mixed-case brand terms.
    """
    tokens = [t for t in text.split(' ') if t]
    if not tokens:
        return ''
    whole_all_lower_or_upper = text.islower() or text.isupper()
    return ' '.join(
        _capitalize_word(tok, is_first=(idx == 0), force_title=whole_all_lower_or_upper)
        for idx, tok in enumerate(tokens)
    )


def clean_typed_text(
    raw_value,
    *,
    field_label: str = 'Category',
    max_length: int = 100,
    required: bool = True,
) -> str:
    """
    Validate and sanitize user-typed category/type strings:
    - Trims spaces & collapses repeated whitespace
    - Rejects HTML tags / scripts with a plain-English ValidationError
    - Enforces required & max_length bounds
    """
    raw_str = '' if raw_value is None else str(raw_value)
    if _HTML_OR_SCRIPT_RE.search(raw_str):
        raise ValidationError(
            f'{field_label} cannot contain HTML tags or scripts. Please type plain text only.'
        )

    cleaned = raw_str
    if bleach is not None:
        cleaned = bleach.clean(cleaned, tags=[], attributes={}, strip=True)
    cleaned = re.sub(r'[\x00-\x1f\x7f]', '', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()

    if not cleaned:
        if required:
            raise ValidationError(
                f'{field_label} is required. Please choose an existing suggestion or type a new one.'
            )
        return ''

    if len(cleaned) > max_length:
        raise ValidationError(
            f'{field_label} is too long ({len(cleaned)} characters). Please keep it under {max_length} characters.'
        )
    return cleaned


def _existing_values_for_scope(scope: str) -> list[str]:
    values = []
    for app_label, model_name, field_name in SCOPE_MODEL_REFS.get(scope, []):
        try:
            model_cls = apps.get_model(app_label, model_name)
            for v in (
                model_cls.objects.exclude(**{field_name: ''})
                .order_by()
                .values_list(field_name, flat=True)
                .distinct()
            ):
                if v:
                    values.append(str(v).strip())
        except Exception:
            continue
    return values


def invalidate_scope_suggestions_cache(scope: str = '') -> None:
    """Invalidate cached combobox suggestions and public filter caches for one scope or all scopes."""
    if scope:
        cache.delete(f'bohn_typed_suggestions_{scope}')
    else:
        for sc, _ in TypedOption.SCOPE_CHOICES:
            cache.delete(f'bohn_typed_suggestions_{sc}')
    cache.delete_many(['home_page_context', 'public_programs_list', 'public_opportunities_list'])


def _sync_story_category_row(name: str, old_name: str = ''):
    """Keep core.Category synchronized when managing Story & Submission categories."""
    from core.models import Category
    target_slug = slugify(name)[:50] or 'story-category'
    if old_name:
        existing = Category.objects.filter(name__iexact=old_name).first()
        if existing:
            candidate = target_slug
            idx = 2
            while Category.objects.filter(slug=candidate).exclude(pk=existing.pk).exists():
                candidate = f'{target_slug[:45]}-{idx}'
                idx += 1
            existing.name = name[:100]
            existing.slug = candidate
            existing.save(update_fields=['name', 'slug'])
            return existing
    existing_by_name = Category.objects.filter(name__iexact=name).first()
    if existing_by_name:
        return existing_by_name
    candidate = target_slug
    idx = 2
    while Category.objects.filter(slug=candidate).exists():
        candidate = f'{target_slug[:45]}-{idx}'
        idx += 1
    return Category.objects.create(name=name[:100], slug=candidate)


def _ensure_typed_option(scope: str, canonical_name: str, legacy_code: str = '', skip_lookup: bool = False) -> TypedOption:
    if not skip_lookup:
        existing = TypedOption.objects.filter(scope=scope, name__iexact=canonical_name, is_deleted=False).first()
        if existing:
            return existing
    deleted_dup = TypedOption.objects.filter(scope=scope, name__iexact=canonical_name, is_deleted=True).first()
    if deleted_dup:
        deleted_dup.restore()
        if scope == SCOPE_STORY_CATEGORY:
            _sync_story_category_row(deleted_dup.name)
        invalidate_scope_suggestions_cache(scope)
        return deleted_dup

    base_slug = slugify(canonical_name)[:100] or 'category'
    candidate = base_slug
    idx = 2
    while TypedOption.objects.filter(scope=scope, slug=candidate).exists():
        suffix = f'-{idx}'
        candidate = f'{base_slug[:115 - len(suffix)]}{suffix}'
        idx += 1
    try:
        opt = TypedOption.objects.create(
            scope=scope,
            name=canonical_name[:100],
            slug=candidate,
            legacy_code=legacy_code,
        )
        if scope == SCOPE_STORY_CATEGORY:
            _sync_story_category_row(opt.name)
        invalidate_scope_suggestions_cache(scope)
        return opt
    except IntegrityError:
        return TypedOption.objects.filter(scope=scope, name__iexact=canonical_name).first()


def sync_all_scopes_to_typed_options() -> None:
    """Ensure every category/type across all 9 system groups has a managed TypedOption row."""
    from core.models import Category

    # 1. Seed legacy display options
    for scope_code, code_map in LEGACY_SCOPE_MAPS.items():
        for leg_code, leg_name in code_map.items():
            if not TypedOption.objects.filter(scope=scope_code).filter(
                Q(name__iexact=leg_name) | Q(legacy_code__iexact=leg_code)
            ).exists():
                _ensure_typed_option(scope_code, leg_name, legacy_code=leg_code)

    # 2. Sync Story Categories (core.Category)
    for cat in Category.objects.all().order_by('name'):
        if not TypedOption.objects.filter(scope=SCOPE_STORY_CATEGORY, name__iexact=cat.name, is_deleted=False).exists():
            _ensure_typed_option(SCOPE_STORY_CATEGORY, cat.name)

    # 3. Sync any active direct DB values from all linked models
    for scope_code in SCOPE_MODEL_REFS:
        legacy_map = LEGACY_SCOPE_MAPS.get(scope_code, {})
        for raw_val in _existing_values_for_scope(scope_code):
            low = raw_val.lower()
            mapped_name = legacy_map.get(low, raw_val)
            exists = TypedOption.objects.filter(scope=scope_code).filter(
                Q(name__iexact=raw_val) | Q(name__iexact=mapped_name) | Q(legacy_code__iexact=raw_val)
            ).exists()
            if not exists:
                _ensure_typed_option(scope_code, mapped_name, legacy_code=(raw_val if low in legacy_map else ''))


def normalize_typed_value(
    scope: str,
    raw_value,
    *,
    field_label: str = 'Category',
    max_length: int = 100,
    required: bool = True,
    create: bool = True,
) -> str:
    """
    Clean, case-insensitively deduplicate against existing TypedOptions/records,
    normalize capitalization, and auto-create a TypedOption entry if new.
    """
    cleaned = clean_typed_text(raw_value, field_label=field_label, max_length=max_length, required=required)
    if not cleaned:
        return ''

    canonical = smart_capitalize_typed_text(cleaned)[:max_length]

    # 1. Single case-insensitive lookup in managed registry for cleaned or canonical
    existing_opt = (
        TypedOption.objects.filter(scope=scope, is_deleted=False)
        .filter(Q(name__iexact=cleaned) | Q(name__iexact=canonical))
        .first()
    )
    if existing_opt:
        return existing_opt.name

    # 2. Exact case-insensitive match against existing records in DB
    cleaned_low = cleaned.lower()
    for val in _existing_values_for_scope(scope):
        if val.lower() == cleaned_low:
            canonical_existing = smart_capitalize_typed_text(val) if val.lower() in KNOWN_ACRONYMS else val
            if create:
                _ensure_typed_option(scope, canonical_existing, skip_lookup=(canonical_existing.lower() == canonical.lower()))
            return canonical_existing

    # 3. Create new canonical option without repeating the lookup we already ran in step 1
    if create:
        opt = _ensure_typed_option(scope, canonical, skip_lookup=True)
        if opt:
            return opt.name
    return canonical


def get_suggestions_for_scope(scope: str) -> list[str]:
    """Return ordered unique suggestions combining active TypedOptions and active model values."""
    cache_key = f'bohn_typed_suggestions_{scope}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    ordered_results = []
    seen_lower = set()
    for opt in TypedOption.objects.filter(scope=scope, is_active=True, is_deleted=False).order_by('display_order', 'name'):
        low = opt.name.strip().lower()
        if low and low not in seen_lower:
            seen_lower.add(low)
            ordered_results.append(opt.name.strip())

    disabled_names = {
        n.strip().lower()
        for n in TypedOption.objects.filter(scope=scope).filter(Q(is_active=False) | Q(is_deleted=True)).values_list('name', flat=True)
    }

    legacy_map = LEGACY_SCOPE_MAPS.get(scope, {})
    for val in _existing_values_for_scope(scope):
        display_val = legacy_map.get(val, val).strip()
        low = display_val.lower()
        if low and low not in seen_lower and low not in disabled_names:
            seen_lower.add(low)
            ordered_results.append(display_val)

    cache.set(cache_key, ordered_results, 300)
    return ordered_results


def resolve_filter_values(scope: str, filter_param: str) -> list[str]:
    """
    Given a URL query filter (?track=..., ?category=..., ?support=...),
    return all equivalent values to match in DB queries (slugs, legacy codes, canonical names).
    """
    q = re.sub(r'\s+', ' ', (filter_param or '')).strip()
    if not q or q.lower() == 'all':
        return []

    matches = {q}
    q_low = q.lower()
    q_slug = slugify(q)

    legacy_map = LEGACY_SCOPE_MAPS.get(scope, {})
    if q_low in legacy_map:
        matches.add(legacy_map[q_low])
    for leg_code, leg_name in legacy_map.items():
        if leg_name.lower() == q_low or slugify(leg_name) == q_slug:
            matches.add(leg_code)
            matches.add(leg_name)

    for opt in TypedOption.objects.filter(scope=scope).filter(
        Q(name__iexact=q) | Q(slug__iexact=q) | Q(slug__iexact=q_slug) | Q(legacy_code__iexact=q)
    ):
        matches.add(opt.name)
        if opt.legacy_code:
            matches.add(opt.legacy_code)

    for val in _existing_values_for_scope(scope):
        if val.lower() == q_low or (q_slug and slugify(val) == q_slug):
            matches.add(val)

    return list(matches)


def build_iexact_filter_q(field_name: str, candidate_values: list[str]) -> Q:
    q_obj = Q()
    for val in candidate_values:
        if val:
            q_obj |= Q(**{f'{field_name}__iexact': val})
    return q_obj


def get_filter_pills_for_scope(scope: str, active_queryset, field_name: str) -> list[tuple[str, str]]:
    """
    Build clean (query_value, display_label) tuples for public filter pills
    from actual active records in the queryset.
    """
    legacy_map = LEGACY_SCOPE_MAPS.get(scope, {})
    opts_by_lower = {
        opt.name.lower(): opt for opt in TypedOption.objects.filter(scope=scope)
    }
    opts_by_legacy = {
        opt.legacy_code.lower(): opt for opt in opts_by_lower.values() if opt.legacy_code
    }

    pills = {}
    for raw_val in active_queryset.exclude(**{field_name: ''}).values_list(field_name, flat=True):
        val = (raw_val or '').strip()
        if not val:
            continue
        low = val.lower()
        opt = opts_by_lower.get(low) or opts_by_legacy.get(low)
        if opt:
            pill_key = opt.slug
            pill_label = opt.name
        else:
            pill_label = legacy_map.get(low, val)
            pill_key = slugify(pill_label) or pill_label
        if pill_key not in pills:
            pills[pill_key] = pill_label

    return sorted(pills.items(), key=lambda item: item[1].lower())


def get_option_usage_breakdown(option: TypedOption) -> dict:
    """Count all records across linked models referencing this TypedOption (canonical or legacy code)."""
    candidates = [option.name]
    if option.legacy_code:
        candidates.append(option.legacy_code)
    total = 0
    breakdown = []

    if option.scope == SCOPE_STORY_CATEGORY:
        from core.models import Story, StorySubmission
        st_cnt = Story.objects.filter(category__name__iexact=option.name).count()
        sub_cnt = StorySubmission.objects.filter(category__name__iexact=option.name).count()
        total = st_cnt + sub_cnt
        breakdown.append({'model': 'Stories', 'count': st_cnt})
        breakdown.append({'model': 'Story Submissions', 'count': sub_cnt})
        return {'total': total, 'breakdown': breakdown}

    for app_label, model_name, field_name in SCOPE_MODEL_REFS.get(option.scope, []):
        model_cls = apps.get_model(app_label, model_name)
        q_filter = build_iexact_filter_q(field_name, candidates)
        cnt = model_cls.objects.filter(q_filter).count()
        total += cnt
        breakdown.append({'model': model_cls._meta.verbose_name_plural, 'count': cnt})
    return {'total': total, 'breakdown': breakdown}


@transaction.atomic
def rename_typed_option(option: TypedOption, new_raw_name: str, *, actor=None, request=None) -> tuple[TypedOption, str]:
    """
    Rename a TypedOption and cascade the update across all linked models.
    If the new name matches another existing active TypedOption in the same scope, merges them.
    """
    cleaned = clean_typed_text(new_raw_name, field_label='Category Name', max_length=100, required=True)
    new_canonical = smart_capitalize_typed_text(cleaned)[:100]

    existing_target = (
        TypedOption.objects.filter(scope=option.scope, name__iexact=new_canonical, is_deleted=False)
        .exclude(pk=option.pk)
        .first()
    )
    if existing_target:
        updated_count = merge_typed_options(option, existing_target, actor=actor, request=request)
        return existing_target, f'Merged "{option.name}" into existing "{existing_target.name}" ({updated_count} linked record(s) updated).'

    old_name = option.name
    old_candidates = [old_name]
    if option.legacy_code:
        old_candidates.append(option.legacy_code)

    updated_count = 0
    if option.scope == SCOPE_STORY_CATEGORY:
        from core.models import Story, StorySubmission
        cat_obj = _sync_story_category_row(new_canonical, old_name=old_name)
        if cat_obj:
            Story.objects.filter(category__name__iexact=old_name).exclude(category=cat_obj).update(category=cat_obj)
            StorySubmission.objects.filter(category__name__iexact=old_name).exclude(category=cat_obj).update(category=cat_obj)
            updated_count = Story.objects.filter(category=cat_obj).count() + StorySubmission.objects.filter(category=cat_obj).count()
    else:
        for app_label, model_name, field_name in SCOPE_MODEL_REFS.get(option.scope, []):
            model_cls = apps.get_model(app_label, model_name)
            q_filter = build_iexact_filter_q(field_name, old_candidates)
            updated_count += model_cls.objects.filter(q_filter).update(**{field_name: new_canonical})

    new_slug_base = slugify(new_canonical)[:100] or 'category'
    new_slug = new_slug_base
    idx = 2
    while TypedOption.objects.filter(scope=option.scope, slug=new_slug).exclude(pk=option.pk).exists():
        suffix = f'-{idx}'
        new_slug = f'{new_slug_base[:115 - len(suffix)]}{suffix}'
        idx += 1

    option.name = new_canonical
    option.slug = new_slug
    option.save(update_fields=['name', 'slug', 'updated_at'])
    invalidate_scope_suggestions_cache(option.scope)

    AuditLog.log(
        'CATEGORY_RENAMED',
        actor=actor,
        target_model='TypedOption',
        target_id=option.pk,
        details=f'Renamed {option.get_scope_display()} "{old_name}" -> "{new_canonical}" ({updated_count} record(s) updated)',
        old_values={'name': old_name, 'scope': option.scope},
        new_values={'name': new_canonical, 'updated_records': updated_count},
        request=request,
    )
    return option, f'Renamed "{old_name}" to "{new_canonical}" ({updated_count} linked record(s) updated).'


@transaction.atomic
def merge_typed_options(source: TypedOption, target: TypedOption, *, actor=None, request=None) -> int:
    """
    Merge `source` TypedOption into `target` (same scope): moves all linked records
    to `target` in one transaction and removes `source`.
    """
    if source.pk == target.pk or source.scope != target.scope:
        raise ValueError('Source and target must be different items within the same category type.')

    source_name = source.name
    candidates = [source_name]
    if source.legacy_code:
        candidates.append(source.legacy_code)

    updated_count = 0
    if source.scope == SCOPE_STORY_CATEGORY:
        from core.models import Category, Story, StorySubmission
        src_cat = Category.objects.filter(name__iexact=source_name).first()
        tgt_cat = _sync_story_category_row(target.name)
        if src_cat and tgt_cat and src_cat.pk != tgt_cat.pk:
            updated_count += Story.objects.filter(category=src_cat).update(category=tgt_cat)
            updated_count += StorySubmission.objects.filter(category=src_cat).update(category=tgt_cat)
            src_cat.delete()
    else:
        for app_label, model_name, field_name in SCOPE_MODEL_REFS.get(source.scope, []):
            model_cls = apps.get_model(app_label, model_name)
            q_filter = build_iexact_filter_q(field_name, candidates)
            updated_count += model_cls.objects.filter(q_filter).update(**{field_name: target.name})

    if source.legacy_code and not target.legacy_code:
        target.legacy_code = source.legacy_code
        target.save(update_fields=['legacy_code', 'updated_at'])

    source_id = source.pk
    scope = source.scope
    source.delete()
    invalidate_scope_suggestions_cache(scope)

    AuditLog.log(
        'CATEGORY_MERGED',
        actor=actor,
        target_model='TypedOption',
        target_id=target.pk,
        details=f'Merged {target.get_scope_display()} "{source_name}" (#{source_id}) into "{target.name}" ({updated_count} record(s) updated)',
        old_values={'source_name': source_name, 'source_id': source_id},
        new_values={'target_name': target.name, 'target_id': target.pk, 'updated_records': updated_count},
        request=request,
    )
    return updated_count


def delete_typed_option(option: TypedOption, *, actor=None, request=None):
    """
    Soft-delete a TypedOption to Trash ONLY if no linked records reference it.
    Raises ValueError if still in use.
    """
    usage = get_option_usage_breakdown(option)
    if usage['total'] > 0:
        raise ValueError(
            f'Cannot delete "{option.name}" because it is still assigned to {usage["total"]} record(s). '
            f'Please reassign those records to another value or merge it first.'
        )
    name = option.name
    scope = option.scope
    scope_label = option.get_scope_display()
    opt_id = option.pk
    if scope == SCOPE_STORY_CATEGORY:
        from core.models import Category
        Category.objects.filter(name__iexact=name).delete()
    option.soft_delete(actor=actor)
    invalidate_scope_suggestions_cache(scope)
    AuditLog.log(
        'CATEGORY_DELETED',
        actor=actor,
        target_model='TypedOption',
        target_id=opt_id,
        details=f'Moved unused {scope_label} "{name}" to Trash',
        old_values={'name': name, 'scope': scope_label},
        request=request,
    )


@transaction.atomic
def reassign_and_delete_typed_option(
    source: TypedOption,
    target: TypedOption,
    *,
    actor=None,
    request=None,
) -> int:
    """
    Reassign all linked records from `source` to `target` in one atomic transaction,
    then soft-delete `source` to Trash so Super Admin can restore it if needed.
    """
    if source.pk == target.pk or source.scope != target.scope:
        raise ValueError('Replacement value must be a different item in the same category group.')

    source_name = source.name
    candidates = [source_name]
    if source.legacy_code:
        candidates.append(source.legacy_code)

    updated_count = 0
    if source.scope == SCOPE_STORY_CATEGORY:
        from core.models import Category, Story, StorySubmission
        src_cat = Category.objects.filter(name__iexact=source_name).first()
        tgt_cat = _sync_story_category_row(target.name)
        if src_cat and tgt_cat and src_cat.pk != tgt_cat.pk:
            updated_count += Story.objects.filter(category=src_cat).update(category=tgt_cat)
            updated_count += StorySubmission.objects.filter(category=src_cat).update(category=tgt_cat)
            src_cat.delete()
    else:
        for app_label, model_name, field_name in SCOPE_MODEL_REFS.get(source.scope, []):
            model_cls = apps.get_model(app_label, model_name)
            q_filter = build_iexact_filter_q(field_name, candidates)
            updated_count += model_cls.objects.filter(q_filter).update(**{field_name: target.name})

    source.soft_delete(actor=actor)
    invalidate_scope_suggestions_cache(source.scope)

    AuditLog.log(
        'CATEGORY_REASSIGNED_AND_DELETED',
        actor=actor,
        target_model='TypedOption',
        target_id=source.pk,
        details=(
            f'Reassigned {updated_count} record(s) from "{source_name}" to "{target.name}" '
            f'and moved "{source_name}" to Trash'
        ),
        old_values={'source': source_name, 'reassigned_to': target.name},
        new_values={'updated_records': updated_count, 'is_deleted': True},
        request=request,
    )
    return updated_count


def toggle_typed_option_active(option: TypedOption, *, actor=None, request=None) -> bool:
    """Enable or disable a TypedOption without deleting linked historical records."""
    option.is_active = not option.is_active
    option.save(update_fields=['is_active', 'updated_at'])
    invalidate_scope_suggestions_cache(option.scope)
    state = 'Enabled' if option.is_active else 'Disabled'
    AuditLog.log(
        'CATEGORY_TOGGLED',
        actor=actor,
        target_model='TypedOption',
        target_id=option.pk,
        details=f'{state} {option.get_scope_display()} "{option.name}"',
        new_values={'is_active': option.is_active},
        request=request,
    )
    return option.is_active


def reorder_typed_option(option: TypedOption, display_order: int, *, actor=None, request=None) -> int:
    """Update display_order of a TypedOption and clear cached suggestions."""
    old_order = option.display_order
    option.display_order = max(0, int(display_order))
    option.save(update_fields=['display_order', 'updated_at'])
    invalidate_scope_suggestions_cache(option.scope)
    AuditLog.log(
        'CATEGORY_REORDERED',
        actor=actor,
        target_model='TypedOption',
        target_id=option.pk,
        details=f'Changed display order of "{option.name}" from {old_order} to {option.display_order}',
        old_values={'display_order': old_order},
        new_values={'display_order': option.display_order},
        request=request,
    )
    return option.display_order

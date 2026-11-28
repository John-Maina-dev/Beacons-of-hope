import re
from collections import defaultdict

from django.apps import apps
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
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
    """Invalidate cached combobox suggestions, scope options, and public filter caches for one scope or all scopes."""
    keys = ['home_page_context', 'public_programs_list', 'public_opportunities_list']
    if scope:
        keys.append(f'bohn_typed_suggestions_{scope}')
        keys.append(f'bohn_typed_opts_{scope}')
    else:
        for sc, _ in TypedOption.SCOPE_CHOICES:
            keys.append(f'bohn_typed_suggestions_{sc}')
            keys.append(f'bohn_typed_opts_{sc}')
    cache.delete_many(keys)
    transaction.on_commit(lambda ks=list(keys): cache.delete_many(ks))


def get_scope_options_cached(scope: str) -> list[TypedOption]:
    """Return cached list of all TypedOption rows for a scope (invalidated on every TypedOption mutation)."""
    cache_key = f'bohn_typed_opts_{scope}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    rows = list(TypedOption.objects.filter(scope=scope).order_by('display_order', 'name'))
    cache.set(cache_key, rows, 300)
    return rows


def _unique_typed_slug(scope: str, base_name: str, *, exclude_pk=None) -> str:
    base_slug = slugify(base_name)[:100] or 'category'
    candidate = base_slug
    idx = 2
    qs = TypedOption.objects.filter(scope=scope)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    while qs.filter(slug=candidate).exists():
        suffix = f'-{idx}'
        candidate = f'{base_slug[:115 - len(suffix)]}{suffix}'
        idx += 1
    return candidate


def _merge_slug_history(existing_history, extra_slugs, current_slug: str) -> list[str]:
    seen = set()
    merged = []
    for s in list(existing_history or []) + list(extra_slugs or []):
        clean_s = (s or '').strip().lower()
        if clean_s and clean_s != (current_slug or '').strip().lower() and clean_s not in seen:
            seen.add(clean_s)
            merged.append(clean_s)
    return merged[-25:]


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

    candidate = _unique_typed_slug(scope, canonical_name)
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


def sync_all_scopes_to_typed_options(*, seed_legacy_if_empty: bool = False) -> None:
    """
    Ensure active category/type values stored in linked models have a managed TypedOption row.
    IMPORTANT:
    - Never resurrects merged or permanently deleted legacy defaults!
    - Legacy defaults from LEGACY_SCOPE_MAPS are seeded ONLY when `seed_legacy_if_empty=True`
      and that scope currently has zero TypedOption rows at all (including Trash).
    - Runs in bulk (constant query count) rather than per-value queries.
    """
    from core.models import Category

    all_opts = list(TypedOption.objects.all())
    by_scope_all = defaultdict(list)
    for o in all_opts:
        by_scope_all[o.scope].append(o)

    # 1. Seed legacy display options ONLY for completely empty scopes when explicitly requested
    if seed_legacy_if_empty:
        for scope_code, code_map in LEGACY_SCOPE_MAPS.items():
            if by_scope_all.get(scope_code):
                continue
            for leg_code, leg_name in code_map.items():
                opt = _ensure_typed_option(scope_code, leg_name, legacy_code=leg_code)
                if opt:
                    by_scope_all[scope_code].append(opt)

    # 2. Sync Story Categories (core.Category) that do not already have a TypedOption (including Trash)
    story_known = {o.name.lower() for o in by_scope_all.get(SCOPE_STORY_CATEGORY, [])}
    for cat in Category.objects.all().order_by('name'):
        if cat.name.strip().lower() not in story_known:
            opt = _ensure_typed_option(SCOPE_STORY_CATEGORY, cat.name)
            if opt:
                story_known.add(opt.name.lower())
                by_scope_all[SCOPE_STORY_CATEGORY].append(opt)

    # 3. Sync any unregistered values actively used by linked model rows
    for scope_code in SCOPE_MODEL_REFS:
        legacy_map = LEGACY_SCOPE_MAPS.get(scope_code, {})
        existing_opts = by_scope_all.get(scope_code, [])
        known_names = {o.name.lower() for o in existing_opts}
        known_legacy = {o.legacy_code.lower() for o in existing_opts if o.legacy_code}
        for raw_val in _existing_values_for_scope(scope_code):
            low = raw_val.lower()
            mapped_name = legacy_map.get(low, raw_val)
            if low in known_names or mapped_name.lower() in known_names or low in known_legacy:
                continue
            opt = _ensure_typed_option(
                scope_code,
                mapped_name,
                legacy_code=(raw_val if low in legacy_map else ''),
            )
            if opt:
                known_names.add(opt.name.lower())
                if opt.legacy_code:
                    known_legacy.add(opt.legacy_code.lower())


@transaction.atomic
def create_typed_option(
    scope: str,
    raw_name: str,
    *,
    actor=None,
    request=None,
) -> tuple[TypedOption, str]:
    """
    Create a new managed TypedOption with strict case-insensitive duplicate rejection.
    - Rejects duplicates against existing active/disabled rows with ValidationError (never writes bogus audit logs).
    - If an identical name exists in Trash, restores it cleanly instead of failing with IntegrityError.
    """
    scope_labels = dict(TypedOption.SCOPE_CHOICES)
    if scope not in scope_labels:
        raise ValidationError('Please select a valid category group.')

    cleaned = clean_typed_text(raw_name, field_label='Category Name', max_length=100, required=True)
    canonical = smart_capitalize_typed_text(cleaned)[:100]

    existing = (
        TypedOption.objects.select_for_update()
        .filter(scope=scope, is_deleted=False)
        .filter(Q(name__iexact=cleaned) | Q(name__iexact=canonical))
        .first()
    )
    if existing:
        if not existing.is_active:
            raise ValidationError(
                f'"{existing.name}" already exists in {scope_labels[scope]} (currently Disabled). '
                f'Click "Enable" on that row instead of creating a duplicate.'
            )
        raise ValidationError(
            f'"{existing.name}" already exists in {scope_labels[scope]}. Duplicates are not allowed.'
        )

    trashed = (
        TypedOption.objects.select_for_update()
        .filter(scope=scope, is_deleted=True)
        .filter(Q(name__iexact=cleaned) | Q(name__iexact=canonical))
        .first()
    )
    if trashed:
        trashed.restore()
        if scope == SCOPE_STORY_CATEGORY:
            _sync_story_category_row(trashed.name)
        invalidate_scope_suggestions_cache(scope)
        AuditLog.log(
            'TRASH_ITEM_RESTORED',
            actor=actor,
            target_model='TypedOption',
            target_id=trashed.pk,
            details=f'Restored previously deleted {scope_labels[scope]} "{trashed.name}" from Trash during Add',
            old_values={'is_deleted': True, 'is_active': False, 'name': trashed.name, 'scope': scope},
            new_values={'is_deleted': False, 'is_active': True, 'name': trashed.name, 'slug': trashed.slug},
            request=request,
        )
        return trashed, f'Restored "{trashed.name}" from Trash under {scope_labels[scope]}.'

    slug = _unique_typed_slug(scope, canonical)
    try:
        opt = TypedOption.objects.create(scope=scope, name=canonical, slug=slug)
    except IntegrityError:
        raise ValidationError(f'"{canonical}" already exists in {scope_labels[scope]}.')

    if scope == SCOPE_STORY_CATEGORY:
        _sync_story_category_row(opt.name)

    invalidate_scope_suggestions_cache(scope)
    AuditLog.log(
        'CATEGORY_CREATED',
        actor=actor,
        target_model='TypedOption',
        target_id=opt.pk,
        details=f'Added {scope_labels[scope]}: "{opt.name}"',
        old_values={},
        new_values={
            'name': opt.name,
            'slug': opt.slug,
            'scope': scope,
            'display_order': opt.display_order,
            'is_active': opt.is_active,
        },
        request=request,
    )
    return opt, f'Added category "{opt.name}" under {scope_labels[scope]}.'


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
    cleaned_low = cleaned.lower()

    # 1. Single case-insensitive lookup in managed registry for cleaned or canonical (exact name always wins)
    existing_opt = (
        TypedOption.objects.filter(scope=scope, is_deleted=False)
        .filter(Q(name__iexact=cleaned) | Q(name__iexact=canonical))
        .first()
    )
    if existing_opt:
        return existing_opt.name

    # 1b. Map internal legacy machine codes (snake_case or fixed legacy enum codes, never acronyms like 'ICT')
    legacy_map = LEGACY_SCOPE_MAPS.get(scope, {})
    if cleaned_low in legacy_map and cleaned_low not in KNOWN_ACRONYMS and (
        '_' in cleaned_low
        or scope in (SCOPE_DOCUMENT_CATEGORY, SCOPE_PARTNER_TIER, SCOPE_NEWS_CATEGORY, SCOPE_GALLERY_CATEGORY)
    ):
        mapped = legacy_map[cleaned_low]
        opt_leg = (
            TypedOption.objects.filter(scope=scope, is_deleted=False)
            .filter(Q(legacy_code__iexact=cleaned_low) | Q(name__iexact=mapped))
            .first()
        )
        if opt_leg:
            return opt_leg.name

    # 2. Exact case-insensitive match against existing records in DB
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
    """Return ordered unique suggestions combining active TypedOptions (by display_order, name) and active unregistered values."""
    cache_key = f'bohn_typed_suggestions_{scope}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    ordered_results = []
    seen_lower = set()
    disabled_or_deleted = set()

    for opt in TypedOption.objects.filter(scope=scope).order_by('display_order', 'name'):
        low = opt.name.strip().lower()
        if opt.is_active and not opt.is_deleted:
            if low and low not in seen_lower:
                seen_lower.add(low)
                ordered_results.append(opt.name.strip())
        else:
            if low:
                disabled_or_deleted.add(low)
            if opt.legacy_code:
                disabled_or_deleted.add(opt.legacy_code.strip().lower())

    legacy_map = LEGACY_SCOPE_MAPS.get(scope, {})
    for val in _existing_values_for_scope(scope):
        val_low = val.strip().lower()
        display_val = legacy_map.get(val_low, val).strip()
        low = display_val.lower()
        if low and low not in seen_lower and low not in disabled_or_deleted and val_low not in disabled_or_deleted:
            seen_lower.add(low)
            ordered_results.append(display_val)

    cache.set(cache_key, ordered_results, 300)
    return ordered_results


def get_active_story_categories_ordered(only_with_published_stories: bool = False):
    """
    Return core.Category objects that are active (not disabled/deleted in TypedOption),
    ordered by (TypedOption.display_order, name.lower()).
    When `only_with_published_stories=True`, returns ONLY categories attached to at least
    one publicly visible story.
    """
    from django.utils import timezone
    from core.models import Category, Story

    qs = Category.objects.all()
    if only_with_published_stories:
        now = timezone.now()
        pub_cat_ids = (
            Story.objects.filter(
                Q(status=Story.STATUS_PUBLISHED) | Q(status=Story.STATUS_SCHEDULED, scheduled_at__lte=now)
            )
            .exclude(category_id__isnull=True)
            .values_list('category_id', flat=True)
            .distinct()
        )
        qs = qs.filter(id__in=pub_cat_ids)

    opts_by_lower = {
        opt.name.strip().lower(): opt
        for opt in TypedOption.objects.filter(scope=SCOPE_STORY_CATEGORY)
    }

    visible = []
    for cat in qs:
        opt = opts_by_lower.get(cat.name.strip().lower())
        if opt and (not opt.is_active or opt.is_deleted):
            continue
        order_key = (opt.display_order if opt else 999999, cat.name.strip().lower())
        visible.append((order_key, cat))

    visible.sort(key=lambda pair: pair[0])
    return [cat for _, cat in visible]


def resolve_redirect_slug_for_scope(scope: str, filter_param: str) -> str | None:
    """
    If `filter_param` matches a historical `previous_slugs` entry on an active TypedOption
    (created when a category was renamed or merged), return the current canonical `slug` so
    public filter URLs can cleanly redirect old bookmarks.
    """
    q = (filter_param or '').strip().lower()
    if not q or q == 'all':
        return None
    for opt in TypedOption.objects.filter(scope=scope, is_deleted=False, is_active=True).only('slug', 'previous_slugs'):
        if opt.slug.lower() == q:
            return None
        prev = [str(s).lower() for s in (opt.previous_slugs or [])]
        if q in prev:
            return opt.slug
    return None


def resolve_filter_values(scope: str, filter_param: str) -> list[str]:
    """
    Given a URL query filter (?track=..., ?category=..., ?support=...),
    return all equivalent values to match in DB queries (slugs, previous slugs, legacy codes, canonical names).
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

    for opt in TypedOption.objects.filter(scope=scope):
        prev_slugs = [str(s).lower() for s in (opt.previous_slugs or [])]
        if (
            opt.name.lower() == q_low
            or opt.slug.lower() == q_low
            or (q_slug and opt.slug.lower() == q_slug)
            or (opt.legacy_code and opt.legacy_code.lower() == q_low)
            or q_low in prev_slugs
            or (q_slug and q_slug in prev_slugs)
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


def get_filter_pills_for_scope(scope: str, active_queryset, field_name: str, *, raw_values=None) -> list[tuple[str, str]]:
    """
    Build clean (query_value, display_label) tuples for public filter pills
    from actual active/published records in the queryset:
    - Excludes disabled (is_active=False) and deleted (is_deleted=True) TypedOptions.
    - Respects TypedOption.display_order with consistent alphabetical tie-breaking.
    """
    legacy_map = LEGACY_SCOPE_MAPS.get(scope, {})
    all_scope_opts = get_scope_options_cached(scope)
    opts_by_lower = {opt.name.strip().lower(): opt for opt in all_scope_opts}
    opts_by_legacy = {
        opt.legacy_code.strip().lower(): opt for opt in all_scope_opts if opt.legacy_code
    }

    if raw_values is None:
        raw_values = active_queryset.exclude(**{field_name: ''}).values_list(field_name, flat=True).distinct()

    pills = {}
    pill_sort_keys = {}
    for raw_val in raw_values:
        val = (raw_val or '').strip()
        if not val:
            continue
        low = val.lower()
        opt = opts_by_lower.get(low) or opts_by_legacy.get(low)
        if opt is None and low in legacy_map:
            opt = opts_by_lower.get(legacy_map[low].lower())

        if opt is not None:
            # Hide disabled or soft-deleted categories from public filters (existing records keep their value)
            if not opt.is_active or opt.is_deleted:
                continue
            pill_key = opt.slug
            pill_label = opt.name
            sort_key = (opt.display_order, opt.name.lower())
        else:
            pill_label = legacy_map.get(low, val)
            pill_key = slugify(pill_label) or pill_label
            sort_key = (999999, pill_label.lower())

        if pill_key not in pills:
            pills[pill_key] = pill_label
            pill_sort_keys[pill_key] = sort_key

    return sorted(pills.items(), key=lambda item: pill_sort_keys[item[0]])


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


def get_bulk_usage_breakdowns(options_list: list[TypedOption]) -> dict[int, dict]:
    """
    Compute exact usage breakdowns for ANY number of TypedOptions across all 9 scopes
    in a FIXED O(1) number of SQL GROUP BY queries (1 query per linked model),
    eliminating N+1 explosions at scale (200+ options, 10,000+ records).
    """
    from core.models import Story, StorySubmission

    # 1. Pre-aggregate Story & StorySubmission counts grouped by category__name
    story_counts = defaultdict(int)
    for row in Story.objects.exclude(category__isnull=True).values('category__name').annotate(c=Count('id')):
        k = (row['category__name'] or '').strip().lower()
        if k:
            story_counts[k] += row['c']

    submission_counts = defaultdict(int)
    for row in StorySubmission.objects.exclude(category__isnull=True).values('category__name').annotate(c=Count('id')):
        k = (row['category__name'] or '').strip().lower()
        if k:
            submission_counts[k] += row['c']

    # 2. Pre-aggregate text-based linked models (1 GROUP BY query per model ref)
    model_agg = {}
    for scope_code, refs in SCOPE_MODEL_REFS.items():
        scope_tables = []
        for app_label, model_name, field_name in refs:
            model_cls = apps.get_model(app_label, model_name)
            counts_map = defaultdict(int)
            for row in model_cls.objects.exclude(**{field_name: ''}).values(field_name).annotate(c=Count('id')):
                k = (row[field_name] or '').strip().lower()
                if k:
                    counts_map[k] += row['c']
            scope_tables.append((model_cls._meta.verbose_name_plural, counts_map))
        model_agg[scope_code] = scope_tables

    # 3. Assemble exact per-option breakdowns in O(N) Python memory
    usage_by_id = {}
    for opt in options_list:
        if opt.scope == SCOPE_STORY_CATEGORY:
            k = opt.name.strip().lower()
            st_cnt = story_counts.get(k, 0)
            sub_cnt = submission_counts.get(k, 0)
            usage_by_id[opt.pk] = {
                'total': st_cnt + sub_cnt,
                'breakdown': [
                    {'model': 'Stories', 'count': st_cnt},
                    {'model': 'Story Submissions', 'count': sub_cnt},
                ],
            }
            continue

        keys = {opt.name.strip().lower()}
        if opt.legacy_code:
            keys.add(opt.legacy_code.strip().lower())

        total = 0
        breakdown = []
        for verbose_plural, counts_map in model_agg.get(opt.scope, []):
            cnt = sum(counts_map.get(k, 0) for k in keys)
            total += cnt
            breakdown.append({'model': verbose_plural, 'count': cnt})
        usage_by_id[opt.pk] = {'total': total, 'breakdown': breakdown}

    return usage_by_id


@transaction.atomic
def rename_typed_option(option: TypedOption, new_raw_name: str, *, actor=None, request=None) -> tuple[TypedOption, str]:
    """
    Atomically rename a TypedOption and cascade the update across all linked models.
    - Blocks renaming to a name that already exists in the same group (active, disabled, or in Trash)
      with a clear ValidationError (never silently merges or crashes with IntegrityError).
    - Records the previous slug in `previous_slugs` so old public filter bookmarks keep working.
    """
    try:
        option = TypedOption.objects.select_for_update().get(pk=option.pk, is_deleted=False)
    except TypedOption.DoesNotExist:
        raise ValidationError('This category was already deleted or merged by another administrator.')

    cleaned = clean_typed_text(new_raw_name, field_label='Category Name', max_length=100, required=True)
    new_canonical = smart_capitalize_typed_text(cleaned)[:100]

    if new_canonical == option.name:
        return option, f'No change: "{option.name}" already has that exact name.'

    existing_target = (
        TypedOption.objects.select_for_update()
        .filter(scope=option.scope, is_deleted=False)
        .filter(Q(name__iexact=cleaned) | Q(name__iexact=new_canonical))
        .exclude(pk=option.pk)
        .first()
    )
    if existing_target:
        raise ValidationError(
            f'Cannot rename "{option.name}" to "{existing_target.name}" because "{existing_target.name}" '
            f'already exists in {option.get_scope_display()}. Use "Merge" instead if you want to combine them.'
        )

    trashed_conflict = (
        TypedOption.objects.select_for_update()
        .filter(scope=option.scope, is_deleted=True)
        .filter(Q(name__iexact=cleaned) | Q(name__iexact=new_canonical))
        .exclude(pk=option.pk)
        .first()
    )
    if trashed_conflict:
        raise ValidationError(
            f'Cannot rename "{option.name}" to "{trashed_conflict.name}" because a deleted category with that '
            f'name is currently in Trash. Restore or permanently delete it from Trash first.'
        )

    old_name = option.name
    old_slug = option.slug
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

    new_slug = _unique_typed_slug(option.scope, new_canonical, exclude_pk=option.pk)
    prev_slugs = _merge_slug_history(option.previous_slugs, [old_slug] if old_slug != new_slug else [], new_slug)

    option.name = new_canonical
    option.slug = new_slug
    option.previous_slugs = prev_slugs
    option.save(update_fields=['name', 'slug', 'previous_slugs', 'updated_at'])
    invalidate_scope_suggestions_cache(option.scope)

    AuditLog.log(
        'CATEGORY_RENAMED',
        actor=actor,
        target_model='TypedOption',
        target_id=option.pk,
        details=f'Renamed {option.get_scope_display()} "{old_name}" -> "{new_canonical}" ({updated_count} record(s) updated)',
        old_values={'name': old_name, 'slug': old_slug, 'scope': option.scope},
        new_values={'name': new_canonical, 'slug': new_slug, 'updated_records': updated_count},
        request=request,
    )
    return option, f'Renamed "{old_name}" to "{new_canonical}" ({updated_count} linked record(s) updated).'


@transaction.atomic
def merge_typed_options(source: TypedOption, target: TypedOption, *, actor=None, request=None) -> int:
    """
    Atomically merge `source` TypedOption into `target` (same scope):
    - Locks both rows in deterministic PK order to prevent concurrent race conditions / deadlocks.
    - Blocks merging into self, cross-scope, deleted, or DISABLED target.
    - Moves ALL linked records (including unpublished & soft-deleted records) across every linked model.
    - Retires `source` to Trash (`soft_delete`) so it disappears from active lists, is never resurrected,
      and supports safe rollback from Trash + AuditLog record IDs.
    """
    if not source or not target:
        raise ValueError('Both source and target categories must be provided.')
    if source.pk == target.pk:
        raise ValueError('Cannot merge a category into itself. Choose a different target category.')

    locked_ids = sorted([source.pk, target.pk])
    locked_map = {
        o.pk: o
        for o in TypedOption.objects.select_for_update().filter(pk__in=locked_ids).order_by('pk')
    }
    source = locked_map.get(source.pk)
    target = locked_map.get(target.pk)
    if not source or source.is_deleted:
        raise ValueError('The source category has already been merged or deleted.')
    if not target or target.is_deleted:
        raise ValueError('The target category is no longer available.')
    if source.scope != target.scope:
        raise ValueError('Source and target must belong to the same category group.')
    if not target.is_active:
        raise ValueError(
            f'Cannot merge into disabled category "{target.name}". Enable it first or choose an active target.'
        )

    source_name = source.name
    source_slug = source.slug
    source_id = source.pk
    scope = source.scope
    candidates = [source_name]
    if source.legacy_code:
        candidates.append(source.legacy_code)

    updated_count = 0
    moved_record_ids = {}
    if scope == SCOPE_STORY_CATEGORY:
        from core.models import Category, Story, StorySubmission
        src_cat = Category.objects.filter(name__iexact=source_name).first()
        tgt_cat = _sync_story_category_row(target.name)
        if src_cat and tgt_cat and src_cat.pk != tgt_cat.pk:
            story_ids = list(Story.objects.filter(category=src_cat).values_list('id', flat=True))
            sub_ids = list(StorySubmission.objects.filter(category=src_cat).values_list('id', flat=True))
            if story_ids:
                updated_count += Story.objects.filter(pk__in=story_ids).update(category=tgt_cat)
                moved_record_ids['core.Story'] = story_ids[:500]
            if sub_ids:
                updated_count += StorySubmission.objects.filter(pk__in=sub_ids).update(category=tgt_cat)
                moved_record_ids['core.StorySubmission'] = sub_ids[:500]
            src_cat.delete()
    else:
        for app_label, model_name, field_name in SCOPE_MODEL_REFS.get(scope, []):
            model_cls = apps.get_model(app_label, model_name)
            q_filter = build_iexact_filter_q(field_name, candidates)
            ids = list(model_cls.objects.filter(q_filter).values_list('id', flat=True))
            if ids:
                updated_count += model_cls.objects.filter(pk__in=ids).update(**{field_name: target.name})
                moved_record_ids[f'{app_label}.{model_name}'] = ids[:500]

    # Preserve source's slug history on target so old public bookmarks resolve seamlessly
    target_update_fields = ['previous_slugs', 'updated_at']
    target.previous_slugs = _merge_slug_history(
        target.previous_slugs,
        [source_slug] + list(source.previous_slugs or []),
        target.slug,
    )
    if source.legacy_code and not target.legacy_code:
        target.legacy_code = source.legacy_code
        target_update_fields.append('legacy_code')
    target.save(update_fields=target_update_fields)

    # Retire source to Trash (removes from active list, blocks resurrection, enables rollback)
    source.soft_delete(actor=actor)
    invalidate_scope_suggestions_cache(scope)

    AuditLog.log(
        'CATEGORY_MERGED',
        actor=actor,
        target_model='TypedOption',
        target_id=target.pk,
        details=f'Merged {target.get_scope_display()} "{source_name}" (#{source_id}) into "{target.name}" ({updated_count} record(s) updated; source moved to Trash)',
        old_values={
            'source_name': source_name,
            'source_slug': source_slug,
            'source_id': source_id,
            'scope': scope,
            'moved_record_ids': moved_record_ids,
        },
        new_values={
            'target_name': target.name,
            'target_id': target.pk,
            'updated_records': updated_count,
            'source_archived_to_trash': True,
        },
        request=request,
    )
    return updated_count


@transaction.atomic
def delete_typed_option(option: TypedOption, *, actor=None, request=None):
    """
    Atomically soft-delete a TypedOption to Trash ONLY if no linked records reference it.
    Raises ValueError if still in use or already deleted.
    """
    try:
        option = TypedOption.objects.select_for_update().get(pk=option.pk, is_deleted=False)
    except TypedOption.DoesNotExist:
        raise ValueError('This category has already been moved to Trash.')

    usage = get_option_usage_breakdown(option)
    if usage['total'] > 0:
        raise ValueError(
            f'Cannot delete "{option.name}" because it is still assigned to {usage["total"]} record(s). '
            f'Please reassign those records to another value or merge it first.'
        )
    name = option.name
    slug = option.slug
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
        old_values={'name': name, 'slug': slug, 'scope': scope, 'is_deleted': False},
        new_values={'is_deleted': True, 'is_active': False},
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
    Blocks self, cross-scope, deleted, or disabled target.
    """
    if not source or not target:
        raise ValueError('Both source and replacement categories must be provided.')
    if source.pk == target.pk:
        raise ValueError('Replacement value must be a different item in the same category group.')

    locked_ids = sorted([source.pk, target.pk])
    locked_map = {
        o.pk: o
        for o in TypedOption.objects.select_for_update().filter(pk__in=locked_ids).order_by('pk')
    }
    source = locked_map.get(source.pk)
    target = locked_map.get(target.pk)
    if not source or source.is_deleted:
        raise ValueError('The source category has already been deleted.')
    if not target or target.is_deleted:
        raise ValueError('The replacement category is no longer available.')
    if source.scope != target.scope:
        raise ValueError('Replacement value must be a different item in the same category group.')
    if not target.is_active:
        raise ValueError(
            f'Cannot reassign records into disabled category "{target.name}". Enable it first or choose an active replacement.'
        )

    source_name = source.name
    source_slug = source.slug
    scope = source.scope
    candidates = [source_name]
    if source.legacy_code:
        candidates.append(source.legacy_code)

    updated_count = 0
    moved_record_ids = {}
    if scope == SCOPE_STORY_CATEGORY:
        from core.models import Category, Story, StorySubmission
        src_cat = Category.objects.filter(name__iexact=source_name).first()
        tgt_cat = _sync_story_category_row(target.name)
        if src_cat and tgt_cat and src_cat.pk != tgt_cat.pk:
            story_ids = list(Story.objects.filter(category=src_cat).values_list('id', flat=True))
            sub_ids = list(StorySubmission.objects.filter(category=src_cat).values_list('id', flat=True))
            if story_ids:
                updated_count += Story.objects.filter(pk__in=story_ids).update(category=tgt_cat)
                moved_record_ids['core.Story'] = story_ids[:500]
            if sub_ids:
                updated_count += StorySubmission.objects.filter(pk__in=sub_ids).update(category=tgt_cat)
                moved_record_ids['core.StorySubmission'] = sub_ids[:500]
            src_cat.delete()
    else:
        for app_label, model_name, field_name in SCOPE_MODEL_REFS.get(scope, []):
            model_cls = apps.get_model(app_label, model_name)
            q_filter = build_iexact_filter_q(field_name, candidates)
            ids = list(model_cls.objects.filter(q_filter).values_list('id', flat=True))
            if ids:
                updated_count += model_cls.objects.filter(pk__in=ids).update(**{field_name: target.name})
                moved_record_ids[f'{app_label}.{model_name}'] = ids[:500]

    target.previous_slugs = _merge_slug_history(
        target.previous_slugs,
        [source_slug] + list(source.previous_slugs or []),
        target.slug,
    )
    target.save(update_fields=['previous_slugs', 'updated_at'])

    source.soft_delete(actor=actor)
    invalidate_scope_suggestions_cache(scope)

    AuditLog.log(
        'CATEGORY_REASSIGNED_AND_DELETED',
        actor=actor,
        target_model='TypedOption',
        target_id=source.pk,
        details=(
            f'Reassigned {updated_count} record(s) from "{source_name}" to "{target.name}" '
            f'and moved "{source_name}" to Trash'
        ),
        old_values={
            'source': source_name,
            'source_slug': source_slug,
            'scope': scope,
            'reassigned_to': target.name,
            'moved_record_ids': moved_record_ids,
        },
        new_values={'updated_records': updated_count, 'is_deleted': True, 'target_id': target.pk},
        request=request,
    )
    return updated_count


@transaction.atomic
def toggle_typed_option_active(option: TypedOption, *, actor=None, request=None) -> bool:
    """Enable or disable a TypedOption without deleting linked historical records."""
    option = TypedOption.objects.select_for_update().get(pk=option.pk, is_deleted=False)
    old_active = bool(option.is_active)
    option.is_active = not old_active
    option.save(update_fields=['is_active', 'updated_at'])
    invalidate_scope_suggestions_cache(option.scope)
    state = 'Enabled' if option.is_active else 'Disabled'
    AuditLog.log(
        'CATEGORY_TOGGLED',
        actor=actor,
        target_model='TypedOption',
        target_id=option.pk,
        details=f'{state} {option.get_scope_display()} "{option.name}"',
        old_values={'is_active': old_active, 'name': option.name, 'scope': option.scope},
        new_values={'is_active': option.is_active},
        request=request,
    )
    return option.is_active


@transaction.atomic
def reorder_typed_option(option: TypedOption, display_order: int, *, actor=None, request=None) -> int:
    """Update display_order of a TypedOption and clear cached suggestions."""
    option = TypedOption.objects.select_for_update().get(pk=option.pk, is_deleted=False)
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
        old_values={'display_order': old_order, 'name': option.name, 'scope': option.scope},
        new_values={'display_order': option.display_order},
        request=request,
    )
    return option.display_order


@transaction.atomic
def restore_typed_option(option: TypedOption, *, actor=None, request=None) -> TypedOption:
    """
    Safely restore a soft-deleted TypedOption from Trash with its slug and display_order intact.
    Blocks restoration with a clear ValidationError if an active/disabled value with the same
    case-insensitive name already exists in the same group.
    """
    try:
        option = TypedOption.objects.select_for_update().get(pk=option.pk, is_deleted=True)
    except TypedOption.DoesNotExist:
        raise ValidationError('This category is no longer in Trash.')

    conflict = (
        TypedOption.objects.select_for_update()
        .filter(scope=option.scope, name__iexact=option.name, is_deleted=False)
        .exclude(pk=option.pk)
        .first()
    )
    if conflict:
        raise ValidationError(
            f'Cannot restore "{option.name}" because "{conflict.name}" already exists in '
            f'{option.get_scope_display()}. Rename or remove the existing value first.'
        )

    # Preserve original slug unless another row took it while this one was in Trash
    slug_taken = (
        TypedOption.objects.filter(scope=option.scope, slug=option.slug)
        .exclude(pk=option.pk)
        .exists()
    )
    if slug_taken:
        option.slug = _unique_typed_slug(option.scope, option.name, exclude_pk=option.pk)
        option.save(update_fields=['slug', 'updated_at'])

    option.restore()
    if option.scope == SCOPE_STORY_CATEGORY:
        _sync_story_category_row(option.name)
    invalidate_scope_suggestions_cache(option.scope)

    AuditLog.log(
        'TRASH_ITEM_RESTORED',
        actor=actor,
        target_model='TypedOption',
        target_id=option.pk,
        details=f'Restored TypedOption from Trash: {option.name} ({option.get_scope_display()})',
        old_values={'is_deleted': True, 'is_active': False, 'name': option.name, 'scope': option.scope},
        new_values={
            'is_deleted': False,
            'is_active': True,
            'name': option.name,
            'slug': option.slug,
            'display_order': option.display_order,
        },
        request=request,
    )
    return option

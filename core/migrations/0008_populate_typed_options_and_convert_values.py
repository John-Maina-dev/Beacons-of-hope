import re
from django.db import migrations
from django.utils.text import slugify


LEGACY_SCOPE_MAPS = {
    'program_track': {
        'ict': 'Youth Digital Skills & Software Apprenticeship',
        'agriculture': 'Climate-Smart Agriculture & Hydroponics Incubator',
        'entrepreneurship': 'Agri-Business & Green Micro-Enterprise',
    },
    'opportunity_category': {
        'agriculture': 'Climate-Smart Agriculture & Agroforestry',
        'ict': 'ICT, Coding & Technical Mentorship',
        'web_media': 'Digital Media, Video & Storytelling',
        'fundraising': 'Grant Writing & Resource Mobilization',
        'community': 'Community Welfare & Youth Empowerment',
    },
    'partnership_support': {
        'sponsor_project': 'Sponsor a Youth / Agriculture Cohort',
        'equipment': 'Donate Hardware (Laptops, Solar, Drip Kits)',
        'collaboration': 'Strategic Curriculum & Research Collaboration',
        'grant': 'Institutional Seed Grant / Project Funding',
    },
}


def _unique_slug(TypedOption, scope, name):
    base = slugify(name)[:100] or 'category'
    candidate = base
    idx = 2
    while TypedOption.objects.filter(scope=scope, slug=candidate).exists():
        suffix = f'-{idx}'
        candidate = f'{base[:115 - len(suffix)]}{suffix}'
        idx += 1
    return candidate


def _ensure_option(TypedOption, scope, name, legacy_code=''):
    opt = TypedOption.objects.filter(scope=scope, name__iexact=name).first()
    if opt:
        if legacy_code and not opt.legacy_code:
            opt.legacy_code = legacy_code
            opt.save(update_fields=['legacy_code'])
        return opt
    return TypedOption.objects.create(
        scope=scope,
        name=name[:100],
        slug=_unique_slug(TypedOption, scope, name),
        legacy_code=legacy_code,
    )


def forwards_convert_typed_values(apps, schema_editor):
    TypedOption = apps.get_model('core', 'TypedOption')
    Program = apps.get_model('programs', 'Program')
    VolunteerOpportunity = apps.get_model('volunteers', 'VolunteerOpportunity')
    VolunteerApplication = apps.get_model('volunteers', 'VolunteerApplication')
    PartnershipProposal = apps.get_model('partnerships', 'PartnershipProposal')

    # 1. Seed canonical options preserving legacy codes for URL/filter backwards-compatibility
    for scope, mapping in LEGACY_SCOPE_MAPS.items():
        for leg_code, display_name in mapping.items():
            _ensure_option(TypedOption, scope, display_name, legacy_code=leg_code)

    # 2. Convert existing records in Program, VolunteerOpportunity, VolunteerApplication, PartnershipProposal
    targets = [
        (Program, 'track', 'program_track'),
        (VolunteerOpportunity, 'category', 'opportunity_category'),
        (VolunteerApplication, 'area_of_interest', 'opportunity_category'),
        (PartnershipProposal, 'support_type', 'partnership_support'),
    ]

    for model_cls, field_name, scope in targets:
        legacy_map = LEGACY_SCOPE_MAPS[scope]
        for obj in model_cls.objects.all():
            raw_val = re.sub(r'\s+', ' ', (getattr(obj, field_name) or '')).strip()
            if not raw_val:
                continue
            low = raw_val.lower()
            new_val = legacy_map.get(low, raw_val)[:100]
            opt = _ensure_option(TypedOption, scope, new_val)
            if opt and new_val != getattr(obj, field_name):
                setattr(obj, field_name, opt.name)
                obj.save(update_fields=[field_name])


def backwards_restore_legacy_codes(apps, schema_editor):
    TypedOption = apps.get_model('core', 'TypedOption')
    Program = apps.get_model('programs', 'Program')
    VolunteerOpportunity = apps.get_model('volunteers', 'VolunteerOpportunity')
    VolunteerApplication = apps.get_model('volunteers', 'VolunteerApplication')
    PartnershipProposal = apps.get_model('partnerships', 'PartnershipProposal')

    targets = [
        (Program, 'track', 'program_track'),
        (VolunteerOpportunity, 'category', 'opportunity_category'),
        (VolunteerApplication, 'area_of_interest', 'opportunity_category'),
        (PartnershipProposal, 'support_type', 'partnership_support'),
    ]
    for model_cls, field_name, scope in targets:
        reverse_map = {
            opt.name.lower(): opt.legacy_code
            for opt in TypedOption.objects.filter(scope=scope).exclude(legacy_code='')
        }
        for obj in model_cls.objects.all():
            val = (getattr(obj, field_name) or '').strip().lower()
            if val in reverse_map:
                setattr(obj, field_name, reverse_map[val])
                obj.save(update_fields=[field_name])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0007_typedoption'),
        ('programs', '0004_alter_program_track'),
        ('volunteers', '0003_alter_volunteerapplication_area_of_interest_and_more'),
        ('partnerships', '0003_alter_partnershipproposal_support_type'),
    ]

    operations = [
        migrations.RunPython(forwards_convert_typed_values, backwards_restore_legacy_codes),
    ]

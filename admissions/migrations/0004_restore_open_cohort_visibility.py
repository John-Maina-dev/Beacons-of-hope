from django.db import migrations


def restore_open_cohort_visibility(apps, schema_editor):
    Cohort = apps.get_model('admissions', 'Cohort')
    TraineeApplication = apps.get_model('admissions', 'TraineeApplication')
    # Fix cohorts created via the dashboard modal where status='open' but is_active was silently saved as False
    Cohort.objects.filter(status='open', is_active=False).update(is_active=True)
    # Sync enrolled_count from existing accepted applications
    for cohort in Cohort.objects.all():
        accepted = TraineeApplication.objects.filter(
            cohort_id=cohort.id,
            status='accepted',
            is_deleted=False,
        ).count()
        if accepted != cohort.enrolled_count:
            cohort.enrolled_count = accepted
            cohort.save(update_fields=['enrolled_count'])


def reverse_noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('admissions', '0003_cohort_application_opens_date_cohort_enrolled_count_and_more'),
    ]

    operations = [
        migrations.RunPython(restore_open_cohort_visibility, reverse_noop),
    ]

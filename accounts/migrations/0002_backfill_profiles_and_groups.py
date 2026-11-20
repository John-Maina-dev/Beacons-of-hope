from django.db import migrations
from django.utils import timezone


def backfill_profiles_and_groups(apps, schema_editor):
    User = apps.get_model('auth', 'User')
    Group = apps.get_model('auth', 'Group')
    Profile = apps.get_model('accounts', 'Profile')

    user_group, _ = Group.objects.get_or_create(name='User')
    admin_group, _ = Group.objects.get_or_create(name='Admin')
    super_admin_group, _ = Group.objects.get_or_create(name='Super Admin')

    now = timezone.now()
    for user in User.objects.all():
        if user.is_superuser:
            role = 'super_admin'
            target_group = super_admin_group
        elif user.is_staff:
            role = 'admin'
            target_group = admin_group
        else:
            role = 'user'
            target_group = user_group

        Profile.objects.get_or_create(
            user=user,
            defaults={
                'role': role,
                'status': 'approved',
                'approved_at': now,
            },
        )
        user.groups.add(target_group)


def reverse_noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(backfill_profiles_and_groups, reverse_noop),
    ]


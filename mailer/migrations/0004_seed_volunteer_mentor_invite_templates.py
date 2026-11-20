from django.db import migrations


def seed_invite_templates(apps, schema_editor):
    from mailer.models import EmailTemplate
    EmailTemplate.seed_default_templates()


def reverse_noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('mailer', '0003_alter_emailconfiguration_port'),
    ]

    operations = [
        migrations.RunPython(seed_invite_templates, reverse_noop),
    ]

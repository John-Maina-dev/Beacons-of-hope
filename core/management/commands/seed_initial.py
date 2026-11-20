import getpass
import os

from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import Profile
from core.models import HomeSection, SiteSetting
from donations.models import PaymentIntegrationConfig
from mailer.models import EmailConfiguration, EmailTemplate


class Command(BaseCommand):
    help = (
        'Production-safe initial setup: creates default roles, seeded EmailTemplate records, '
        'empty SiteSetting / EmailConfiguration / PaymentIntegrationConfig singletons, '
        'and creates the initial Super Admin if none exists.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--noinput', '--no-input', action='store_true', dest='noinput', help='Do not prompt interactively for superuser credentials.')
        parser.add_argument('--username', type=str, default='', help='Initial superuser username (optional).')
        parser.add_argument('--email', type=str, default='', help='Initial superuser email (optional).')
        parser.add_argument('--password', type=str, default='', help='Initial superuser password (optional; avoid passing on shared shells).')

    @transaction.atomic
    def handle(self, *args, **options):
        self.stdout.write(self.style.NOTICE('Running production-safe seed_initial...'))

        # 1. Roles / Permission Groups
        for _role_key, role_label in Profile.ROLE_CHOICES:
            Group.objects.get_or_create(name=role_label)
        self.stdout.write(self.style.SUCCESS('Verified role groups.'))

        # 2. Email Templates (defaults only; editable in Dashboard -> Mailer)
        templates = EmailTemplate.seed_default_templates()
        self.stdout.write(self.style.SUCCESS(f'Verified {len(templates)} EmailTemplate records.'))

        # 3. Singleton Configuration Records (zero fake numbers or credentials)
        site_settings = SiteSetting.get_solo()
        EmailConfiguration.get_solo()
        PaymentIntegrationConfig.get_solo()
        self.stdout.write(self.style.SUCCESS(f'Verified SiteSetting, EmailConfiguration, and PaymentIntegrationConfig singletons ({site_settings.site_name}).'))

        # 4. Homepage Section Registry (Impact Stats hidden & empty until admin adds counters)
        section_specs = [
            ('about', 'About Us & Purpose', 1, True),
            ('programs', 'Vocational Programs', 2, True),
            ('stats', 'Impact Stats Counters', 3, False),
            ('gallery', 'Gallery Highlights', 4, True),
            ('news', 'Chronicles & News', 5, True),
            ('testimonials', 'Voices of Impact (Testimonials)', 6, True),
            ('team', 'Leadership & Team', 7, True),
            ('partners', 'Partners & Allies', 8, True),
            ('cta', 'Call to Action Banner', 9, True),
        ]
        for key, label, order, visible in section_specs:
            HomeSection.objects.get_or_create(
                section_key=key,
                defaults={'name': label, 'order': order, 'is_visible': visible},
            )
        self.stdout.write(self.style.SUCCESS('Verified HomeSection defaults (Impact Stats hidden by default).'))

        # 5. Initial Super Admin Prompt / Creation (only if none exists)
        existing_super = User.objects.filter(is_superuser=True).first()
        if existing_super:
            self.stdout.write(f'Super Admin already exists (@{existing_super.username}); skipping superuser creation.')
            return

        username = (options.get('username') or os.environ.get('DJANGO_SUPERUSER_USERNAME', '')).strip()
        email = (options.get('email') or os.environ.get('DJANGO_SUPERUSER_EMAIL', '')).strip()
        password = options.get('password') or os.environ.get('DJANGO_SUPERUSER_PASSWORD', '')

        if not options.get('noinput') and (not username or not password):
            self.stdout.write(self.style.WARNING('No Super Admin user exists yet. Create the initial Super Admin account:'))
            try:
                if not username:
                    username = input('Super Admin username [admin]: ').strip() or 'admin'
                if not email:
                    email = input('Super Admin email: ').strip()
                while not password:
                    p1 = getpass.getpass('Super Admin password: ')
                    p2 = getpass.getpass('Password (again): ')
                    if p1 != p2:
                        self.stderr.write('Passwords did not match. Try again.')
                        continue
                    if len(p1) < 8:
                        self.stderr.write('Use at least 8 characters for production security.')
                        continue
                    password = p1
            except (EOFError, KeyboardInterrupt):
                self.stdout.write(self.style.WARNING('\nSkipped interactive superuser prompt.'))
                return

        if username and password:
            user = User.objects.create_superuser(username=username, email=email, password=password)
            profile, _ = Profile.objects.get_or_create(
                user=user,
                defaults={'role': Profile.ROLE_SUPER_ADMIN, 'status': Profile.STATUS_APPROVED},
            )
            profile.role = Profile.ROLE_SUPER_ADMIN
            profile.status = Profile.STATUS_APPROVED
            profile.save()
            profile.sync_role_and_groups()
            self.stdout.write(self.style.SUCCESS(f'Created Super Admin account: @{user.username}'))
        else:
            self.stdout.write(self.style.WARNING('No Super Admin created (--noinput without credentials). Run createsuperuser or re-run seed_initial interactively.'))


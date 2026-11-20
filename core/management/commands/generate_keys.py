import secrets

from cryptography.fernet import Fernet
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Generate fresh cryptographic SECRET_KEY and FIELD_ENCRYPTION_KEY values for .env.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--include-callback-token',
            action='store_true',
            help='Also generate an MPESA_CALLBACK_TOKEN secret.',
        )

    def handle(self, *args, **options):
        secret_key = secrets.token_urlsafe(48)  # 64 URL-safe chars (~384 bits), safe in .env without quoting
        field_key = Fernet.generate_key().decode('utf-8')

        self.stdout.write('# Copy these freshly generated secrets into your git-ignored .env file:')
        self.stdout.write(f'SECRET_KEY={secret_key}')
        self.stdout.write(f'FIELD_ENCRYPTION_KEY={field_key}')

        if options.get('include_callback_token'):
            callback_token = secrets.token_urlsafe(24)
            self.stdout.write(f'MPESA_CALLBACK_TOKEN={callback_token}')


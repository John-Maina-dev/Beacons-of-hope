from django.core.management.base import BaseCommand, CommandError

from donations.models import PaymentIntegrationConfig
from donations.paypal import test_paypal_connection


class Command(BaseCommand):
    help = 'Verify PayPal configuration (.env / DB overrides) and run a live OAuth + webhook check (secrets masked).'

    def handle(self, *args, **options):
        config = PaymentIntegrationConfig.get_solo()
        masked = config.masked_secrets
        env_mode = config.get_paypal_environment()
        base_url = config.get_paypal_base_url()
        currency = config.get_paypal_currency()

        self.stdout.write('=== PayPal Integration Diagnostics ===')
        self.stdout.write(f'Enabled         : {config.paypal_enabled}')
        self.stdout.write(f'Environment     : {env_mode}')
        self.stdout.write(f'API Base URL    : {base_url}')
        self.stdout.write(f'Default Currency: {currency}')
        self.stdout.write(f'Client ID       : {masked.get("paypal_client_id") or "<NOT SET>"}')
        self.stdout.write(f'Client Secret   : {masked.get("paypal_client_secret") or "<NOT SET>"}')
        self.stdout.write(f'Webhook ID      : {masked.get("paypal_webhook_id") or "<NOT SET>"}')

        ok, msg, _diag = test_paypal_connection(config)
        if not ok:
            raise CommandError(f'PayPal check FAILED: {msg}')

        self.stdout.write(self.style.SUCCESS(f'PayPal check PASSED: {msg}'))

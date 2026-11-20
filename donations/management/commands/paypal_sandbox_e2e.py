from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.test import RequestFactory

from donations.models import Donation, PaymentIntegrationConfig
from donations.paypal import (
    PayPalError,
    capture_paypal_order,
    create_paypal_order_v2,
    recheck_paypal_order,
    test_paypal_connection,
)


class Command(BaseCommand):
    help = (
        'Run a REAL PayPal Sandbox Orders v2 test (no mocks): '
        'creates a sandbox order, outputs the PayPal approval URL, '
        'or captures/re-checks an approved sandbox order.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--amount', default='10.00', help='Sandbox gift amount (default: 10.00)')
        parser.add_argument('--currency', default='USD', choices=['USD', 'EUR'], help='Currency (USD or EUR)')
        parser.add_argument('--email', default='sandbox-donor@example.com', help='Donor email for receipt')
        parser.add_argument('--capture', default='', help='Existing PayPal Order ID to capture after browser approval')
        parser.add_argument('--recheck', default='', help='Existing Donation transaction_reference to re-check against PayPal')

    def handle(self, *args, **options):
        config = PaymentIntegrationConfig.get_solo()
        if config.get_paypal_environment() != PaymentIntegrationConfig.PAYPAL_SANDBOX:
            raise CommandError(
                'Refusing to run sandbox E2E test while PAYPAL_ENV is set to LIVE. '
                'Set PAYPAL_ENV=sandbox first.'
            )

        ok, msg, _diag = test_paypal_connection(config)
        if not ok:
            raise CommandError(f'PayPal Sandbox connectivity failed: {msg}')
        self.stdout.write(self.style.SUCCESS(f'Sandbox Auth OK: {msg}'))

        rf = RequestFactory()
        fake_req = rf.post('/donations/paypal/orders/create/', HTTP_HOST='127.0.0.1:8000')

        if options['recheck']:
            donation = Donation.objects.filter(transaction_reference=options['recheck']).first()
            if not donation:
                raise CommandError(f'Donation {options["recheck"]} not found.')
            status_val, note = recheck_paypal_order(donation, request=fake_req)
            donation.refresh_from_db()
            self.stdout.write(f'Recheck Result: status={status_val} receipt={donation.receipt_number} capture={donation.paypal_capture_id}')
            self.stdout.write(f'Detail: {note}')
            return

        if options['capture']:
            cap_ok, code, donor_msg, detail, donation = capture_paypal_order(options['capture'], request=fake_req)
            if not cap_ok:
                raise CommandError(f'Capture failed ({code}): {donor_msg} | {detail}')
            self.stdout.write(
                self.style.SUCCESS(
                    f'Captured & Verified! ref={donation.transaction_reference} '
                    f'status={donation.status} receipt={donation.receipt_number} '
                    f'capture_id={donation.paypal_capture_id}'
                )
            )
            return

        donation = Donation.objects.create(
            donor_name='PayPal Sandbox Verification Donor',
            donor_email=options['email'],
            donor_country='United States',
            amount=Decimal(str(options['amount'])),
            currency=options['currency'],
            frequency=Donation.ONE_TIME,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_PENDING,
        )
        try:
            order = create_paypal_order_v2(donation, fake_req)
        except PayPalError as exc:
            donation.status = Donation.STATUS_FAILED
            donation.failure_reason = str(exc)
            donation.save(update_fields=['status', 'failure_reason'])
            raise CommandError(f'Failed to create sandbox order: {exc}')

        self.stdout.write(self.style.SUCCESS('Real PayPal Sandbox Order Created:'))
        self.stdout.write(f'  Donation Ref : {order["reference"]}')
        self.stdout.write(f'  Order ID     : {order["order_id"]}')
        self.stdout.write(f'  Amount       : {order["currency"]} {order["amount"]}')
        self.stdout.write(f'  Approve URL  : {order["approve_url"]}')
        self.stdout.write('')
        self.stdout.write('Next step: open the Approve URL in a browser, log in with your PayPal Sandbox Personal Buyer account, approve payment, and then run:')
        self.stdout.write(f'  python manage.py paypal_sandbox_e2e --capture {order["order_id"]}')
